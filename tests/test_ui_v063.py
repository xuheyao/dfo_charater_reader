"""Independent pose outfit snapshots, responsive bounded batches and compact HUD."""
from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import unittest

from PIL import Image
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_ui import studio_catalog
import test_ui_v05 as v05
from dfo_reader import wardrobe_state as states
from dfo_reader.contracts import PoseTable, ThumbnailCell
from dfo_reader.ui import MainWindow


class BatchService(v05.PreviewService):
    def __init__(self):
        super().__init__()
        self.batches = []
        self.batch_outfits = []
        self.block_from = None
        self.batch_entered, self.batch_gate = threading.Event(), threading.Event()
        self.block_once = False
        self.budget_over = False

    def pose_library(self, character_id):
        return (PoseTable(f"{character_id}.npk::body.img", "body.img", 246),)

    def pose_thumbnail_batch(self, character_id, table_id, indices, progress=None, *, outfit=None,
                             apply_outfit=True, keep_hair=False):
        indices = tuple(indices)
        self.batches.append(indices)
        snapshot = deepcopy(outfit)
        self.batch_outfits.append((snapshot, apply_outfit, keep_hair))
        result = []
        for position, index in enumerate(indices):
            if self.block_from is not None and index >= self.block_from and not self.block_once:
                self.block_once = True
                self.batch_entered.set()
                while not self.batch_gate.wait(.005):
                    if progress:
                        progress("讀取圖片 1/8")
            if progress:
                progress("原始姿勢")
            overlay = self.render_overlay(character_id, snapshot, apply_outfit, keep_hair)
            image = Image.new("RGBA", (32, 48))
            for layer in self._layers(character_id, index, overlay):
                image.alpha_composite(layer.image, (16 + int(layer.x), 40 + int(layer.y)))
            result.append(ThumbnailCell(str(index), str(index), image, image_index=index,
                                       source_paths=(f"fixture::{table_id}#IMG{index}",)))
            if progress:
                progress(f"已準備姿勢縮圖 IMG {index} · {position + 1}/{len(indices)}")
        return tuple(result)

    def runtime_budget_status(self):
        return {"budget_bytes": 5 * 1024 ** 3, "tracked_processes": 1, "over_budget": self.budget_over}


class UiV063Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v05.StudioV05Tests.setUp
    wait = v05.StudioV05Tests.wait

    def tearDown(self):
        for service in self.services:
            service.batch_gate.set()
        v05.StudioV05Tests.tearDown(self)

    def window(self, service=None, settings_name=None, *, wait_complete=True):
        service = service or BatchService()
        self.services.append(service)
        path = Path(self.temporary.name) / (settings_name or f"v063-{len(self.windows)}.ini")
        window = MainWindow(service, root="fixture", auto_scan=False, settings=QSettings(str(path), QSettings.IniFormat))
        self.windows.append(window)
        window.resize(1366, 768)
        window.show()
        window._scan_complete(0, studio_catalog())
        self.wait(lambda: window._clip is not None)
        if wait_complete:
            self.wait(lambda: not window._workers)
        return window

    def test_current_table_finishes_in_background_and_cached_page_navigation_needs_no_reads(self):
        service = BatchService()
        window = self.window(service)
        self.assertEqual(window._pose_preload_total, 246)
        self.assertEqual(window._pose_preload_target, 246)
        self.assertEqual(window._pose_seen_indices, set(range(246)))
        self.assertTrue(all(1 <= len(batch) <= 8 for batch in service.batches))
        before = len(service.batches)
        window.pose_browser.request_page(1)
        self.wait(lambda: not window._workers)
        self.assertEqual(window._pose_preload_target, 246)
        self.assertEqual(window._pose_seen_indices, set(range(246)))
        self.assertEqual(len(service.batches), before)
        before = len(service.batches)
        window.pose_browser.request_page(7)
        self.wait(lambda: not window._workers)
        self.assertEqual(len(service.batches), before)
        self.assertEqual(window.pose_browser.page, 7)
        self.assertEqual(window._pose_preload_target, 246)
        self.assertEqual(window._pose_seen_indices, set(range(246)))
        self.assertLessEqual(window._pose_thumb_bytes, window._pose_cache_limit())

    def test_first_chunk_is_visible_while_next_chunk_waits_and_cancel_stops_further_batches(self):
        service = BatchService()
        service.block_from = 8
        window = self.window(service, wait_complete=False)
        self.wait(service.batch_entered.is_set)
        self.assertTrue(all(not tile.icon().isNull() for tile in window.pose_browser.tiles[:8]))
        self.assertTrue(any(tile.icon().isNull() for tile in window.pose_browser.tiles[8:]))
        self.assertEqual(window.preview._loading_text, "讀取圖片：8/246")
        self.assertNotIn("\n", window.preview._loading_text)
        self.assertTrue(window.source_dialog.isAncestorOf(window.loading_cancel))
        self.assertFalse(window.preview.isAncestorOf(window.loading_panel))
        window._cancel_loading()
        calls = len(service.batches)
        service.batch_gate.set()
        self.wait(lambda: not window._workers)
        window._poll_runtime_budget()
        self.app.processEvents()
        self.assertEqual(len(service.batches), calls)
        self.assertTrue(window._pose_preload_blocked)
        self.assertEqual(window.preview._loading_text, "")

    def test_hud_advances_for_each_prepared_image_before_the_chunk_is_published(self):
        service = BatchService()
        service.block_from = 3
        window = self.window(service, wait_complete=False)
        self.wait(service.batch_entered.is_set)
        self.wait(lambda: window.preview._loading_text == "讀取圖片：3/246")
        self.assertEqual(window._pose_seen_indices, set())
        service.batch_gate.set()
        self.wait(lambda: not window._workers)
        self.assertEqual(window._pose_seen_indices, set(range(246)))

    def test_live_outfit_does_not_recompute_gallery_and_template_drives_pose_preview(self):
        service = BatchService()
        window = self.window(service)
        original_pose_outfit = deepcopy(window._pose_outfit)
        batches = len(service.batches)
        window._choose_wardrobe_item("coat", "archer:coat:1")
        self.wait(lambda: not window._workers)
        self.assertEqual(len(service.batches), batches)
        self.assertEqual(window._pose_outfit, original_pose_outfit)
        window._gallery_pose_selected(window.pose_browser.table_id, 1)
        self.wait(lambda: not window._workers)
        coat = next(layer for layer in window._frames[0].layers if layer.name == "coat")
        self.assertIn("coat0.img", coat.source)
        live_before = deepcopy(window._outfit)
        self.assertTrue(window._save_pose_outfit_template("current", label="原始姿勢專用"))
        self.wait(lambda: not window._workers)
        self.assertEqual(window._outfit, live_before)
        self.assertEqual(window._pose_outfit["coat"]["item_id"], "archer:coat:1")
        coat = next(layer for layer in window._frames[0].layers if layer.name == "coat")
        self.assertIn("coat1.img", coat.source)
        batches = len(service.batches)
        window._choose_wardrobe_item("coat", "archer:coat:3")
        self.wait(lambda: not window._workers)
        self.assertEqual(len(service.batches), batches)
        self.assertEqual(window._pose_outfit["coat"]["item_id"], "archer:coat:1")
        self.assertIn("coat1.img", next(layer.source for layer in window._frames[0].layers if layer.name == "coat"))
        window.pose_browser.apply_outfit_check.setChecked(False)
        self.wait(lambda: not window._workers)
        self.assertEqual([layer.name for layer in window._frames[0].layers], ["body"])
        window.pose_browser.keep_hair_check.setChecked(True)
        self.wait(lambda: not window._workers)
        self.assertEqual([layer.name for layer in window._frames[0].layers], ["body", "hair"])

    def test_template_persists_by_character_job_and_rename_keeps_cached_images(self):
        service = BatchService()
        window = self.window(service, "templates.ini")
        window._choose_wardrobe_item("coat", "archer:coat:1")
        self.wait(lambda: not window._workers)
        window._save_pose_outfit_template("current", label="A")
        self.wait(lambda: not window._workers)
        calls = len(service.batches)
        generation = window._pose_page_generation
        self.assertTrue(window._save_pose_outfit_template("existing", label="重新命名"))
        self.assertEqual(len(service.batches), calls)
        self.assertEqual(window._pose_page_generation, generation)
        self.assertIn("重新命名", window.pose_browser.template_button.toolTip())
        job_id = str(window._job.id)
        template = states.pose_outfit_template(window._session, "fixture-source", "archer", job_id)
        self.assertEqual(template.label, "重新命名")
        self.assertIsNone(states.pose_outfit_template(window._session, "fixture-source", "archer", "other-job"))
        window.close()
        restored = self.window(BatchService(), "templates.ini")
        self.assertEqual(restored._pose_outfit["coat"]["item_id"], "archer:coat:1")
        self.assertIn("重新命名", restored.pose_browser.template_button.toolTip())

    def test_new_template_generation_rejects_old_pending_thumbnail_results(self):
        service = BatchService()
        service.block_from = 8
        window = self.window(service, wait_complete=False)
        self.wait(service.batch_entered.is_set)
        window._choose_wardrobe_item("coat", "archer:coat:1")
        self.assertTrue(window._save_pose_outfit_template("current", label="新快照"))
        self.wait(lambda: window._pose_seen_indices == set(range(246)))
        service.batch_gate.set()
        self.wait(lambda: not window._workers)
        self.assertTrue(all(outfit["coat"]["item_id"] == "archer:coat:1" for outfit, _, _ in service.batch_outfits[2:]))
        self.assertEqual(window._pose_thumb_cache[0].thumbnail.getpixel((16, 20))[:3], (189, 149, 64))

    def test_grid_and_footer_follow_requested_order_and_indices_are_overlay_digits(self):
        window = self.window()
        browser = window.pose_browser
        self.assertEqual(len(browser.tiles), 32)
        self.assertEqual(browser.thumbnail_grid.getItemPosition(23)[:2], (5, 3))
        self.assertTrue(all(tile.text().isdigit() for tile in browser.tiles))
        self.assertEqual(browser.previous_button.mapTo(browser, browser.previous_button.rect().topLeft()).y(),
                         browser.index_jump.mapTo(browser, browser.index_jump.rect().topLeft()).y())
        self.assertGreater(browser.autoplay_button.mapTo(browser, browser.autoplay_button.rect().topLeft()).y(),
                           browser.index_jump.mapTo(browser, browser.index_jump.rect().bottomLeft()).y())
        self.assertGreater(browser.apply_outfit_check.mapTo(browser, browser.apply_outfit_check.rect().topLeft()).y(),
                           browser.autoplay_button.mapTo(browser, browser.autoplay_button.rect().bottomLeft()).y())
        self.assertEqual(browser.template_button.text(), "專屬服裝")
        self.assertGreater(browser.tiles[0].height(), 34)

    def test_background_preload_waits_for_shared_budget_without_replacing_visible_cells(self):
        service = BatchService()
        service.budget_over = True
        window = self.window(service)
        self.assertEqual(window._pose_seen_indices, set(range(32)))
        before = len(service.batches)
        window.pose_browser.request_page(0)
        self.app.processEvents()
        self.assertEqual(len(service.batches), before)
        self.assertTrue(all(not tile.icon().isNull() for tile in window.pose_browser.tiles))
        self.assertEqual(window._pose_preload_target, 246)
        service.budget_over = False
        window._poll_runtime_budget()
        self.wait(lambda: not window._workers)
        self.assertEqual(window._pose_seen_indices, set(range(246)))


if __name__ == "__main__":
    unittest.main()
