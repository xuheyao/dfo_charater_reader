"""Bounded exact pose batches, frozen wardrobe keys and cancelled publication."""
from copy import deepcopy
from hashlib import sha256
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from dfo_reader.contracts import ThumbnailCell
from dfo_reader.service import ReaderError, ReaderService


class PoseBatchTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    setup_body = fixtures.ServiceTests.setup_body
    write_pack = fixtures.ServiceTests.write_pack

    def reader(self):
        self.setup_body()
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        table = reader.pose_library(character.id)[0]
        return reader, character.id, table

    def test_exact_request_order_indices_and_page_wrapper_agree(self):
        reader, character, table = self.reader()
        cells = reader.pose_thumbnail_batch(character, table.id, (2, 0, 1))
        self.assertEqual([cell.image_index for cell in cells], [2, 0, 1])
        self.assertTrue(all(cell.status == "ok" and cell.source_paths[0].endswith("#IMG" + str(cell.image_index)) for cell in cells))
        page = reader.pose_page(character, table.id, page=1, page_size=2)
        self.assertEqual((len(page.items), page.items[0].image_index, page.total_items), (1, 2, 3))
        self.assertEqual(cells[0].thumbnail.tobytes(), page.items[0].thumbnail.tobytes())

    def test_invalid_or_unbounded_batch_is_rejected_without_decode_or_clamp(self):
        reader, character, table = self.reader()
        for indices in ((), range(3), [True], [-1], [3], [0] * 65, [0.0]):
            with self.subTest(indices=indices), patch.object(reader, "_read_source_frame", side_effect=AssertionError("no decode")):
                with self.assertRaises(ReaderError):
                    reader.pose_thumbnail_batch(character, table.id, indices)

    def test_frozen_outfit_survives_caller_mutation_and_cache_isolates_different_templates(self):
        reader, character, table = self.reader()
        outfit = deepcopy(reader.wardrobe(character).default_outfit)
        source = deepcopy(outfit)
        expected = reader.pose_thumbnail_batch(character, table.id, (0,), outfit=source)[0]
        reader._thumbnail_cache.clear()
        reader._thumbnail_bytes = 0
        mutated = False
        def change(message):
            nonlocal mutated
            if not mutated:
                outfit["coat"]["enabled"] = False
                outfit["skin"]["enabled"] = False
                mutated = True
        observed = reader.pose_thumbnail_batch(character, table.id, (0,), change, outfit=outfit)[0]
        self.assertEqual(observed.thumbnail.tobytes(), expected.thumbnail.tobytes())
        hidden = reader.pose_thumbnail_batch(character, table.id, (0,), outfit=outfit)[0]
        self.assertNotEqual(observed.thumbnail.tobytes(), hidden.thumbnail.tobytes())
        with patch.object(reader, "_avatar_layers", side_effect=AssertionError("same frozen template should hit memory cache")):
            again = reader.pose_thumbnail_batch(character, table.id, (0,), outfit=source)[0]
        self.assertEqual(again.thumbnail.tobytes(), expected.thumbnail.tobytes())

    def test_dressed_batch_prepares_source_metadata_once_and_keeps_per_pose_pixels(self):
        reader, character, table = self.reader()
        outfit = deepcopy(reader.wardrobe(character).default_outfit)
        expected = []
        for index in (2, 0, 1):
            clip = reader.load_pose(character, table.id, index, outfit=outfit)
            pixels = reader._composite_thumbnail_layers(clip.frames[0].layers)
            expected.append(reader._fit_thumbnail(pixels).tobytes())
        with patch.object(reader, "_avatar_layers", wraps=reader._avatar_layers) as prepare, \
             patch.object(reader, "load_pose", side_effect=AssertionError("batch must share its render preparation")):
            cells = reader.pose_thumbnail_batch(character, table.id, (2, 0, 1), outfit=outfit)
        self.assertEqual(prepare.call_count, 1)
        self.assertEqual([cell.thumbnail.tobytes() for cell in cells], expected)

    def test_cancellation_after_decode_does_not_publish_cell_to_cache(self):
        reader, character, table = self.reader()
        before = len(reader._thumbnail_cache)
        def cancel(message):
            if message.startswith("已準備姿勢縮圖"):
                raise RuntimeError("fixture generation cancelled")
        with self.assertRaisesRegex(RuntimeError, "generation cancelled"):
            reader.pose_thumbnail_batch(character, table.id, (0,), cancel)
        self.assertEqual(len(reader._thumbnail_cache), before)
        self.assertEqual(reader._thumbnail_bytes, 0)

    def test_managed_batch_cancellation_releases_the_shared_reservation(self):
        from dfo_reader.resource_budget import ResourceBudget
        reader, character, table = self.reader()
        with ResourceBudget(self.root / "runtime") as budget:
            reader._resource_budget = budget
            def cancel(message):
                if message.startswith("已準備姿勢縮圖"):
                    self.assertGreater(budget.status()["reserved_bytes"], 0)
                    raise RuntimeError("fixture managed cancel")
            with self.assertRaisesRegex(RuntimeError, "managed cancel"):
                reader.pose_thumbnail_batch(character, table.id, (0, 1), cancel)
            self.assertEqual(budget.status()["reserved_bytes"], 0)
            self.assertEqual(reader._thumbnail_bytes, 0)
            reader._resource_budget = None

    def test_source_switch_after_decode_never_writes_old_generation_cache(self):
        reader, character, table = self.reader()
        def switch(message):
            if message.startswith("已準備姿勢縮圖"):
                reader.scan(self.root)
        with self.assertRaisesRegex(ReaderError, "來源已切換"):
            reader.pose_thumbnail_batch(character, table.id, (0,), switch)
        self.assertEqual(reader._thumbnail_bytes, 0)

    def test_unavailable_cell_keeps_original_requested_index(self):
        reader, character, table = self.reader()
        original = reader._read_source_frame
        def read(image, index):
            if index == 1:
                raise ReaderError("fixture missing image")
            return original(image, index)
        with patch.object(reader, "_read_source_frame", side_effect=read):
            cells = reader.pose_thumbnail_batch(character, table.id, (2, 1, 0))
        self.assertEqual([cell.image_index for cell in cells], [2, 1, 0])
        self.assertEqual([cell.status for cell in cells], ["ok", "unsupported", "ok"])
        self.assertIsNone(cells[1].thumbnail)


if __name__ == "__main__":
    unittest.main()
