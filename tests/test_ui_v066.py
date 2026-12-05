"""Persistent horizontal resource columns and full current-table thumbnail precache."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import unittest

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSplitter

import test_ui_v063 as v063
from dfo_reader import action_projects as projects
from dfo_reader.contracts import PoseTable


class FullTableService(v063.BatchService):
    def __init__(self, total=640):
        super().__init__()
        self.total = total
        self.budget_bytes = 5 * 1024 ** 3

    def pose_library(self, character_id):
        return (PoseTable(f"{character_id}.npk::body.img", "body.img", self.total),)

    def pose_thumbnail_batch(self, character_id, table_id, indices, progress=None, **kwargs):
        cells = super().pose_thumbnail_batch(character_id, table_id, indices, progress, **kwargs)
        coat = (kwargs.get("outfit") or {}).get("coat", {}).get("item_id", "")
        return tuple(replace(cell, thumbnail=cell.thumbnail.resize((80, 96)), notes=(coat,)) for cell in cells)

    def runtime_budget_status(self):
        return {**super().runtime_budget_status(), "budget_bytes": self.budget_bytes}


class UiV066Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v063.UiV063Tests.setUp
    tearDown = v063.UiV063Tests.tearDown
    wait = v063.UiV063Tests.wait

    def window(self, service=None, settings_name=None, *, wait_complete=True):
        return v063.UiV063Tests.window(self, service or FullTableService(), settings_name, wait_complete=wait_complete)

    def test_complete_action_column_and_eight_pose_rows_stay_visible_with_my_actions(self):
        window = self.window(FullTableService(70))
        for width, height in ((1366, 900), (1366, 768)):
            window.resize(width, height)
            self.app.processEvents()
            self.assertEqual((window.width(), window.height()), (width, height))
            window.resource_tabs.setCurrentWidget(window.local_page)
            self.app.processEvents()
            self.assertTrue(window.pose_browser.isVisible())
            self.assertFalse(window.resource_tabs.isAncestorOf(window.pose_browser))
            self.assertEqual(window.action_pose_splitter.orientation(), Qt.Orientation.Horizontal)
            left = window.action_pose_splitter.widget(0)
            right = window.action_pose_splitter.widget(1)
            self.assertTrue(all(left.isAncestorOf(widget) for widget in (
                window.source_button, window.character_combo, window.job_combo, window.resource_tabs,
                window.my_action_list, window.save_action_button)))
            self.assertTrue(right.isAncestorOf(window.pose_browser))
            self.assertEqual(len(window.pose_browser.tiles), 32)
            for index in range(32):
                self.assertEqual(window.pose_browser.thumbnail_grid.getItemPosition(index)[:2], (index // 4, index % 4))
            self.assertTrue(window.pose_browser.rect().contains(window.pose_browser.tiles[-1].geometry()))
            geometry = (window.timeline.geometry().getRect(), window.preview_timeline_splitter.sizes())
            window.resource_tabs.setCurrentWidget(window.basic_page)
            self.app.processEvents()
            self.assertEqual((window.timeline.geometry().getRect(), window.preview_timeline_splitter.sizes()), geometry)

    def test_horizontal_widths_persist_without_restoring_old_vertical_state(self):
        name = "horizontal.ini"
        settings = QSettings(str(Path(self.temporary.name) / name), QSettings.IniFormat)
        old = QSplitter(Qt.Orientation.Vertical)
        old_state = old.saveState()
        settings.setValue("layout/basicPoseSplitter", old_state)
        settings.sync()
        window = self.window(FullTableService(40), name)
        self.assertEqual(window.action_pose_splitter.orientation(), Qt.Orientation.Horizontal)
        window.action_pose_splitter.setSizes([245, 280])
        self.app.processEvents()
        expected = window.action_pose_splitter.sizes()
        window.close()
        restored = self.window(FullTableService(40), name)
        self.assertEqual(restored.action_pose_splitter.orientation(), Qt.Orientation.Horizontal)
        self.assertTrue(all(abs(a - b) < 4 for a, b in zip(restored.action_pose_splitter.sizes(), expected)))
        self.assertEqual(restored.settings.value("layout/basicPoseSplitter"), old_state)
        self.assertEqual(list(map(int, restored.settings.value("layout/actionPoseHorizontalWidths"))), expected)

    def test_all_640_full_size_thumbnails_remain_cached_and_page_back_needs_no_reads(self):
        service = FullTableService()
        window = self.window(service)
        self.assertEqual(window._pose_preload_target, 640)
        self.assertEqual(window._pose_seen_indices, set(range(640)))
        self.assertEqual([index for batch in service.batches for index in batch], list(range(640)))
        self.assertEqual(len(window._pose_thumb_cache), 640)
        self.assertEqual(window._pose_thumb_bytes, 640 * 80 * 96 * 4)
        self.assertLessEqual(window._pose_thumb_bytes, window._pose_cache_limit())
        calls = len(service.batches)
        window.pose_browser.request_page(19)
        self.wait(lambda: not window._workers)
        self.assertEqual([tile.property("image_index") for tile in window.pose_browser.tiles], list(range(608, 640)))
        window.pose_browser.request_page(0)
        self.wait(lambda: not window._workers)
        self.assertEqual(len(service.batches), calls)
        self.assertTrue(all(not tile.icon().isNull() for tile in window.pose_browser.tiles))

    def test_visible_32_finish_first_and_navigation_preempts_remaining_background_work(self):
        service = FullTableService(320)
        service.block_from = 32
        window = self.window(service, wait_complete=False)
        self.wait(service.batch_entered.is_set)
        self.assertTrue(all(not tile.icon().isNull() for tile in window.pose_browser.tiles))
        self.assertEqual(window._pose_seen_indices, set(range(32)))
        window.pose_browser.request_page(9)
        service.batch_gate.set()
        self.wait(lambda: not window._workers)
        self.assertEqual(service.batches[:4], [tuple(range(start, start + 8)) for start in range(0, 32, 8)])
        self.assertEqual(service.batches[5], tuple(range(288, 296)))
        self.assertEqual(window._pose_seen_indices, set(range(320)))

    def test_template_generation_rejects_old_inflight_outfit_results(self):
        service = FullTableService(80)
        service.block_from = 8
        window = self.window(service, wait_complete=False)
        self.wait(service.batch_entered.is_set)
        old_generation = window._pose_page_generation
        window._choose_wardrobe_item("coat", "archer:coat:1")
        self.assertTrue(window._save_pose_outfit_template("current", label="New pose outfit"))
        service.batch_gate.set()
        self.wait(lambda: not window._workers)
        self.assertGreater(window._pose_page_generation, old_generation)
        self.assertEqual(window._pose_seen_indices, set(range(80)))
        self.assertTrue(all(cell.notes == ("archer:coat:1",) for cell in window._pose_thumb_cache.values()))

    def test_shared_pressure_pauses_after_visible_page_and_small_cache_stays_bounded(self):
        service = FullTableService(160)
        service.budget_over = True
        window = self.window(service)
        self.assertEqual(window._pose_seen_indices, set(range(32)))
        self.assertTrue(all(not tile.icon().isNull() for tile in window.pose_browser.tiles))
        service.budget_over = False
        window._poll_runtime_budget()
        self.wait(lambda: not window._workers)
        self.assertEqual(window._pose_seen_indices, set(range(160)))
        service.budget_bytes = 32 * 1024 * 1024
        window._reset_pose_preload()
        window._request_pose_page(window.pose_browser.table_id, 0)
        self.wait(lambda: not window._workers)
        self.assertEqual(window._pose_seen_indices, set(range(160)))
        self.assertLessEqual(window._pose_thumb_bytes, window._pose_cache_limit() + 32 * 80 * 96 * 4)
        self.assertLess(len(window._pose_thumb_cache), 160)

    def test_my_actions_keeps_target_for_cross_page_ctrl_shift_copy_and_paste(self):
        window = self.window(FullTableService(70))
        action = projects.duplicate_clip(window._clip, window._current_source_ref())
        window._commit_local_action(action, (0,), message="Fixture local timeline")
        self.wait(lambda: not window._workers)
        window.resource_tabs.setCurrentWidget(window.local_page)
        original_count = len(window._local_action.segments)
        QTest.mouseClick(window.pose_browser.tiles[31], Qt.MouseButton.LeftButton)
        self.wait(lambda: not window._workers)
        self.assertIs(window.resource_tabs.currentWidget(), window.local_page)
        self.assertEqual(window._slice_target[0].id, action.id)
        window.pose_browser.request_page(1)
        self.wait(lambda: not window._workers)
        QTest.mouseClick(window.pose_browser.tiles[0], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        self.wait(lambda: not window._workers)
        QTest.mouseClick(window.pose_browser.tiles[2], Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        self.wait(lambda: not window._workers)
        self.assertEqual(window.pose_browser.selected_indices, (31, 32, 33, 34))
        self.assertIs(window.resource_tabs.currentWidget(), window.local_page)
        window.pose_browser.tiles[2].setFocus()
        QTest.keyClick(window.pose_browser.tiles[2], Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(window.pose_browser.tiles[2], Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.wait(lambda: not window._workers)
        self.assertEqual(window._local_action.id, action.id)
        self.assertEqual(len(window._local_action.segments), original_count + 4)
        self.assertEqual(tuple(segment.image_index for segment in window._local_action.segments[1:5]), (31, 32, 33, 34))
        self.assertTrue(window.pose_browser.isVisible())
        self.assertIs(window.resource_tabs.currentWidget(), window.local_page)


if __name__ == "__main__":
    unittest.main()
