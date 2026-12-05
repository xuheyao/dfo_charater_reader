"""Preview overrides and saved-outfit logos use actual guarded standing poses."""
from copy import deepcopy
import struct
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from dfo_reader.body_demos import BodyDemoSet
from dfo_reader.service import ReaderService


class PoseOutfitTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body

    def reader(self):
        self.setup_body()
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        table = reader.pose_library(character.id)[0]
        return reader, character.id, table.id

    def test_nude_hair_override_is_transient_and_preserves_original_pose_and_time(self):
        reader, character, table = self.reader()
        outfit = deepcopy(reader.wardrobe(character).default_outfit)
        outfit["hair"]["enabled"] = False
        before = deepcopy(outfit)
        bare = reader.load_pose(character, table, 2, outfit=outfit, apply_outfit=False)
        hair = reader.load_pose(character, table, 2, outfit=outfit, apply_outfit=False, keep_hair=True)
        dressed = reader.load_pose(character, table, 2, outfit=outfit)
        self.assertEqual([layer.kind for layer in bare.frames[0].layers], ["body"])
        self.assertTrue(any("/hair/" in layer.source for layer in hair.frames[0].layers))
        self.assertFalse(any("/pants/" in layer.source or "/coat/" in layer.source for layer in hair.frames[0].layers))
        self.assertTrue(any("/coat/" in layer.source for layer in dressed.frames[0].layers))
        self.assertFalse(any("/hair/" in layer.source for layer in dressed.frames[0].layers))
        for clip in (bare, hair, dressed):
            self.assertEqual(clip.frames[0].image_index, 2)
            self.assertIsNone(clip.frames[0].duration_ms)
            self.assertIsNone(clip.duration_ms)
            self.assertEqual(clip.sequence_source, "image_slice")
        self.assertEqual(outfit, before)

    def test_pose_page_outfit_and_hair_controls_have_separate_caches(self):
        reader, character, table = self.reader()
        bare = reader.pose_page(character, table, page_size=3, apply_outfit=False)
        hair = reader.pose_page(character, table, page_size=3, apply_outfit=False, keep_hair=True)
        clothed = reader.pose_page(character, table, page_size=3, apply_outfit=True)
        self.assertNotEqual(bare.items[0].thumbnail.tobytes(), hair.items[0].thumbnail.tobytes())
        self.assertEqual([item.image_index for item in clothed.items], [0, 1, 2])
        self.assertNotEqual(bare.items[0].thumbnail.tobytes(), clothed.items[0].thumbnail.tobytes())

    def test_logo_uses_reviewed_standing_index_composes_outfit_and_respects_hidden_slots(self):
        reader, character, table = self.reader()
        reader.close()
        coat = fixtures.IMG.replace("/skin/", "/coat/").replace("body0000", "coat0000a")
        self.write_pack(fixtures.SKIN.replace("skin.npk", "coat.npk"),
                        [(coat, fixtures.image(colors=((255, 255, 0, 255),) * 3, x=7))])
        reader.scan(self.root)
        outfit = deepcopy(reader.wardrobe(character).default_outfit)
        for slot in outfit:
            outfit[slot]["enabled"] = slot in ("skin", "coat")
        reviewed = BodyDemoSet("sm_body0000.img", 3, (2,), (), (), ())
        with patch.dict("dfo_reader.body_demos.DEMOS", {"swordman": reviewed}):
            result = reader.outfit_standing_thumbnail(character, outfit)
            self.assertEqual(result.image_index, 2)
            self.assertEqual(result.icon_kind, "outfit_standing")
            colors = {color for _, color in result.thumbnail.getcolors()}
            self.assertIn((0, 0, 255, 255), colors)
            self.assertIn((255, 255, 0, 255), colors)
            self.assertTrue(any("/coat/" in source for source in result.source_paths))
            outfit["coat"]["enabled"] = False
            hidden = reader.outfit_standing_thumbnail(character, outfit)
            self.assertNotIn((255, 255, 0, 255), {color for _, color in hidden.thumbnail.getcolors()})
            hidden.thumbnail.putpixel((0, 0), (1, 2, 3, 4))
            self.assertNotEqual(reader.outfit_standing_thumbnail(character, outfit).thumbnail.getpixel((0, 0)), (1, 2, 3, 4))

    def test_logo_has_no_arbitrary_image_zero_fallback_when_source_template_differs(self):
        reader, character, _ = self.reader()
        logo = reader.outfit_standing_thumbnail(character)
        self.assertEqual(logo.status, "unavailable")
        self.assertIsNone(logo.thumbnail)
        self.assertIsNone(logo.image_index)

    def test_empty_source_body_keeps_original_index_and_can_show_selected_clothes(self):
        reader, character, _ = self.reader()
        reader.close()
        row = struct.pack("<9i", 14, 6, 1, 1, 4, 10, 0, 10, 10)
        placeholder = b"Neople Img File\0" + struct.pack("<4i", 36, 0, 4, 1) + struct.pack("<i", 1) + b"\0" * 4 + row + b"\x78\x9c\x9d\x92"
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, placeholder)])
        reader.scan(self.root)
        table = reader.pose_library(character)[0]
        bare = reader.pose_page(character, table.id, page_size=1)
        clothed = reader.pose_page(character, table.id, page_size=1, apply_outfit=True)
        self.assertEqual(bare.items[0].status, "empty")
        self.assertEqual(clothed.items[0].status, "ok")
        self.assertEqual(bare.items[0].image_index, clothed.items[0].image_index)

    def test_oversized_composite_logo_is_explained_without_allocating_wide_canvas(self):
        reader, character, _ = self.reader()
        reader.close()
        coat = fixtures.IMG.replace("/skin/", "/coat/").replace("body0000", "coat0000a")
        self.write_pack(fixtures.SKIN.replace("skin.npk", "coat.npk"), [(coat, fixtures.image(x=50000))])
        reader.scan(self.root)
        reviewed = BodyDemoSet("sm_body0000.img", 3, (2,), (), (), ())
        with patch.dict("dfo_reader.body_demos.DEMOS", {"swordman": reviewed}):
            logo = reader.outfit_standing_thumbnail(character)
        self.assertEqual(logo.status, "unsupported")
        self.assertIsNone(logo.thumbnail)
        self.assertTrue(any("畫布大小界限" in note for note in logo.notes))


if __name__ == "__main__":
    unittest.main()
