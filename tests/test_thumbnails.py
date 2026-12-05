"""Thumbnail pages retain all real items/indices with evidence-based colours."""
from __future__ import annotations
import struct
import unittest
import zlib
from unittest.mock import patch
from tests import test_service as fixtures
from dfo_reader.service import ReaderService


class ThumbnailTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body

    def setup_reader(self):
        reader = ReaderService(max_thumbnail_cache_bytes=80 * 96 * 4 * 2)
        self.addCleanup(reader.close)
        self.character = reader.scan(self.root).characters[0]
        return reader

    def test_four_colors_missing_colors_extra_and_unknown_items_are_all_reachable(self):
        self.setup_body()
        root = fixtures.IMG.rsplit("/skin/", 1)[0] + "/coat/"
        entries = []
        for code in (100, 101, 102, 103, 200, 202, 300, 301, 302, 303, 304, 400, 401):
            for suffix in ("a", "b"):
                x = 5 if code != 401 else 7
                entries.append((root + f"sm_coat{code:04d}{suffix}.img",
                    fixtures.image(colors=((code % 255, 1, 2, 255),) * 3, x=x)))
        entries.append((root + "unusual.img", fixtures.image()))
        self.write_pack(fixtures.SKIN.replace("skin.npk", "coat.npk"), entries)
        reader = self.setup_reader()
        first = reader.wardrobe_page(self.character.id, "coat")
        self.assertEqual(len(first.items), 16)
        ids = set()
        for page in range(first.total_pages):
            result = reader.wardrobe_page(self.character.id, "coat", page)
            self.assertEqual(len(result.items), 16)
            for cell in result.items:
                if cell.item_id:
                    ids.add(cell.item_id)
                    self.assertEqual(cell.icon_kind, "component_fallback")
                    self.assertTrue(all(source.endswith(".img") for source in cell.source_paths))
                    location = reader.wardrobe_item_location(self.character.id, "coat", cell.item_id)
                    self.assertEqual(reader.wardrobe_page(self.character.id, "coat", location[0]).items[location[1]].item_id, cell.item_id)
        slot = next(slot for slot in reader.wardrobe(self.character.id).slots if slot.id == "coat")
        self.assertEqual(ids, {item.id for item in slot.items})
        self.assertEqual(len(ids), 14)  # a/b are component layers, not 28 colours
        rows = reader._state.wardrobe_rows[(self.character.id, "coat")]
        color_row = next(row for row in rows if row[0] and row[0].source_code == "0100")
        self.assertEqual([item.color_id for item in color_row], [0, 1, 2, 3])
        missing = next(row for row in rows if row[0] and row[0].source_code == "0200")
        self.assertEqual([item.source_code if item else None for item in missing], ["0200", None, "0202", None])
        mismatched = [row for row in rows if any(item and item.source_code in ("0400", "0401") for item in row)]
        self.assertEqual(len(mismatched), 2)
        self.assertTrue(all(sum(item is not None for item in row) == 1 for row in mismatched))
        self.assertLessEqual(reader._thumbnail_bytes, reader.max_thumbnail_cache_bytes)

    def test_hidden_slots_keep_their_selected_real_thumbnail_and_skin_none_uses_body(self):
        self.setup_body()
        reader = self.setup_reader()
        wardrobe = reader.wardrobe(self.character.id)
        enabled = reader.wardrobe_thumbnails(self.character.id, wardrobe.default_outfit)
        choices = {slot: {**choice, "enabled": False} for slot, choice in wardrobe.default_outfit.items()}
        hidden = reader.wardrobe_thumbnails(self.character.id, choices)
        self.assertEqual(hidden["coat"].item_id, enabled["coat"].item_id)
        self.assertEqual(hidden["coat"].thumbnail.tobytes(), enabled["coat"].thumbnail.tobytes())
        self.assertEqual(hidden["skin"].status, "ok")
        hidden["coat"].thumbnail.putpixel((0, 0), (1, 2, 3, 4))
        fresh = reader.wardrobe_thumbnails(self.character.id, choices)
        self.assertNotEqual(fresh["coat"].thumbnail.getpixel((0, 0)), (1, 2, 3, 4))

    def test_pose_pages_keep_empty_and_unsupported_original_indices(self):
        self.setup_body()
        payloads = (zlib.compress(bytes((0, 0, 255, 255))), zlib.compress(bytes((0, 0, 0, 0))), b"bad!", zlib.compress(bytes((255, 0, 0, 255))))
        metadata = [struct.pack("<9i", 16, 6, 1, 1, len(payload), 4, 6, 10, 10) for payload in payloads]
        image = b"Neople Img File\0" + struct.pack("<4i", 36 * 4, 0, 2, 4) + b"".join(metadata + list(payloads))
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, image)])
        reader = self.setup_reader()
        table = reader.pose_library(self.character.id)[0]
        first = reader.pose_page(self.character.id, table.id, page_size=2)
        second = reader.pose_page(self.character.id, table.id, 1, page_size=2)
        self.assertEqual([cell.image_index for cell in first.items + second.items], [0, 1, 2, 3])
        self.assertEqual([cell.status for cell in first.items + second.items], ["ok", "empty", "unsupported", "ok"])
        self.assertEqual(first.total_items, 4)
        self.assertEqual(first.total_pages, 2)
        self.assertTrue(second.items[0].source_paths[0].endswith("#IMG2"))

    def test_pose_none_means_body_only_and_empty_outfit_uses_distinct_cache_entry(self):
        self.setup_body()
        reader = self.setup_reader()
        table = reader.pose_library(self.character.id)[0]
        bare = reader.pose_page(self.character.id, table.id, page_size=1)
        dressed = reader.pose_page(self.character.id, table.id, page_size=1, outfit={})
        self.assertNotEqual(bare.items[0].thumbnail.tobytes(), dressed.items[0].thumbnail.tobytes())

    def _many_colors(self, groups=8, mismatch=False):
        self.setup_body()
        root = fixtures.IMG.rsplit("/skin/", 1)[0] + "/coat/"
        entries = []
        for group in range(1, groups + 1):
            for color in range(4):
                code = group * 100 + color
                entries.append((root + f"sm_coat{code:04d}a.img",
                                fixtures.image(x=4 + color if mismatch else 4)))
        self.write_pack(fixtures.SKIN.replace("skin.npk", "coat.npk"), entries)

    def test_lazy_split_pages_never_skip_items_and_loaded_page_stays_stable(self):
        self._many_colors(mismatch=True)
        reader = self.setup_reader()
        reached, page = [], 0
        while True:
            result = reader.wardrobe_page(self.character.id, "coat", page)
            reached.extend(cell.item_id for cell in result.items if cell.item_id)
            repeated = reader.wardrobe_page(self.character.id, "coat", page)
            self.assertEqual([cell.item_id for cell in repeated.items], [cell.item_id for cell in result.items])
            self.assertTrue(all("pending" not in cell.notes for cell in result.items))
            if page + 1 >= result.total_pages:
                break
            page += 1
        expected = {item.id for slot in reader.wardrobe(self.character.id).slots if slot.id == "coat" for item in slot.items}
        self.assertEqual(set(reached), expected)
        self.assertEqual(len(reached), len(expected))
        self.assertTrue(result.grouping_complete)
        for item_id in expected:
            located_page, cell = reader.wardrobe_item_location(self.character.id, "coat", item_id)
            self.assertEqual(reader.wardrobe_page(self.character.id, "coat", located_page).items[cell].item_id, item_id)

    def test_light_index_does_no_image_reads_and_page_checks_at_most_sixteen_items(self):
        self._many_colors(groups=100)
        reader = self.setup_reader()
        with patch.object(reader, "_open_image", side_effect=AssertionError("candidate index must not open IMG")):
            rows = reader._wardrobe_color_rows(self.character.id, "coat")
        self.assertEqual(len(rows), 100)
        with patch.object(reader, "_item_shape_signature", return_value=("same-shape",)) as shape:
            result = reader.wardrobe_page(self.character.id, "coat")
        self.assertEqual(shape.call_count, 16)
        self.assertEqual(result.total_items, 400)
        self.assertFalse(result.grouping_complete)

    def test_thirty_two_cell_page_keeps_adjacent_four_color_families_and_location(self):
        self._many_colors(groups=12)
        reader = self.setup_reader()
        with patch.object(reader, "_item_shape_signature", return_value=("same-shape",)) as shape:
            first = reader.wardrobe_page(self.character.id, "coat", page_size=32)
        self.assertEqual((first.page_size, len(first.items), shape.call_count), (32, 32, 32))
        self.assertEqual(first.total_pages, 2)
        for offset in range(0, 32, 4):
            family = first.items[offset:offset + 4]
            self.assertEqual(len({item.group_id for item in family}), 1)
            self.assertEqual([item.color_id for item in family], [0, 1, 2, 3])
        last = reader.wardrobe_page(self.character.id, "coat", 1, page_size=32)
        target = next(item.item_id for item in last.items if item.item_id)
        page, cell = reader.wardrobe_item_location(self.character.id, "coat", target, page_size=32)
        self.assertEqual((page, cell), (1, 0))
        self.assertEqual(reader.wardrobe_page(self.character.id, "coat", page, page_size=32).items[cell].item_id, target)
        legacy_page, legacy_cell = reader.wardrobe_item_location(self.character.id, "coat", target)
        self.assertEqual(reader.wardrobe_page(self.character.id, "coat", legacy_page).items[legacy_cell].item_id, target)

    def test_thirty_two_cell_lazy_split_traversal_and_cancellation_lose_no_ids(self):
        self._many_colors(groups=10, mismatch=True)
        reader = self.setup_reader()
        before = reader._wardrobe_color_rows(self.character.id, "coat")
        def cancel(message):
            raise RuntimeError("cancelled")
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            reader.wardrobe_page(self.character.id, "coat", page_size=32, progress=cancel)
        self.assertIs(reader._state.wardrobe_rows[(self.character.id, "coat")], before)
        ids, page = [], 0
        while True:
            result = reader.wardrobe_page(self.character.id, "coat", page, page_size=32)
            ids.extend(cell.item_id for cell in result.items if cell.item_id)
            if page + 1 >= result.total_pages:
                break
            page += 1
        expected = {item.id for row in before for item in row if item}
        self.assertEqual(set(ids), expected)
        self.assertEqual(len(ids), len(expected))

    def test_cancelled_page_does_not_commit_half_verified_layout(self):
        self._many_colors()
        reader = self.setup_reader()
        initial = reader._wardrobe_color_rows(self.character.id, "coat")
        callbacks = 0
        def cancel(message):
            nonlocal callbacks
            callbacks += 1
            if callbacks == 2:
                raise RuntimeError("cancelled by user")
        with patch.object(reader, "_item_shape_signature", return_value=("same-shape",)):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                reader.wardrobe_page(self.character.id, "coat", progress=cancel)
        self.assertEqual(reader._state.wardrobe_rows[(self.character.id, "coat")], initial)
        self.assertTrue(all(item.grouping_evidence == "pending" for row in initial for item in row if item))

    def test_cancel_during_last_shape_read_is_checked_before_evidence_commit(self):
        self._many_colors(groups=1)
        reader = self.setup_reader()
        initial = reader._wardrobe_color_rows(self.character.id, "coat")
        cancelled = False
        def shape(state, item, progress):
            nonlocal cancelled
            if item.source_code.endswith("03"):
                cancelled = True
            return ("shape",)
        def progress(message):
            if cancelled:
                raise RuntimeError("cancelled during final decode")
        with patch.object(reader, "_item_shape_signature", side_effect=shape):
            with self.assertRaisesRegex(RuntimeError, "final decode"):
                reader.wardrobe_page(self.character.id, "coat", progress=progress)
        self.assertIs(reader._state.wardrobe_rows[(self.character.id, "coat")], initial)


if __name__ == "__main__":
    unittest.main()
