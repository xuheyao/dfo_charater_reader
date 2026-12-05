"""Embedded outfit selection, fixed source-pose0 previews and unchanged workspace state."""
from copy import deepcopy
from pathlib import Path
import threading
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from test_ui_v063 import BatchService
import test_ui_v063 as v063
from dfo_reader import wardrobe_state as states
from dfo_reader.contracts import Clip, Frame
from dfo_reader.pose_outfit_overlay import PREVIEW_ROLE, STATUS_ROLE


class OverlayService(BatchService):
    def __init__(self):
        super().__init__()
        self.preview_calls = []
        self.preview_entered, self.preview_gate = threading.Event(), threading.Event()
        self.hold_previews = False
        self.active_previews = self.peak_previews = 0
        self.preview_lock = threading.Lock()

    def load_clip(self, character_id, job_id, action_id, progress=None, *, outfit=None):
        return Clip("Timed source fixture", tuple(Frame(1000, index, self._layers(character_id, index, outfit), index)
            for index in range(3)), body_sheet_id=f"{character_id}.npk::body.img")

    def pose_thumbnail_batch(self, character_id, table_id, indices, progress=None, **options):
        preview = tuple(indices) == (0,)
        if preview:
            self.preview_calls.append((character_id, table_id, tuple(indices), deepcopy(options.get("outfit"))))
            with self.preview_lock:
                self.active_previews += 1
                self.peak_previews = max(self.peak_previews, self.active_previews)
        try:
            if preview and self.hold_previews:
                self.preview_entered.set()
                while not self.preview_gate.wait(.005):
                    if progress:
                        progress("原始姿勢0預覽等待")
            return super().pose_thumbnail_batch(character_id, table_id, indices, progress, **options)
        finally:
            if preview:
                with self.preview_lock:
                    self.active_previews -= 1


class UiV064Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v063.UiV063Tests.setUp
    wait = v063.UiV063Tests.wait

    def window(self, service=None):
        return v063.UiV063Tests.window(self, service or OverlayService())

    def tearDown(self):
        for service in self.services:
            service.preview_gate.set()
        v063.UiV063Tests.tearDown(self)

    def add_presets(self, window, count):
        coat = next(slot for slot in window._wardrobe.slots if slot.id == "coat").items
        pants = next(slot for slot in window._wardrobe.slots if slot.id == "pants").items
        for number in range(count):
            state = states.select_item(window._wardrobe_state, "coat", coat[number % len(coat)].id)
            state = states.select_item(state, "pants", pants[(number // len(coat)) % len(pants)].id)
            preset = states.new_wardrobe_preset(state, f"服裝 {number:02d}")
            window._session = window._session.upsert_preset(preset)

    def test_overlay_is_embedded_covers_timeline_and_preserves_layout_pose_and_playback(self):
        service = OverlayService()
        window = self.window(service)
        self.add_presets(window, 3)
        window._flush_wardrobe_state()
        window.seek_time(1375)
        window.pose_browser.set_selected(window.pose_browser.table_id, 29)
        before = (window.timeline.geometry().getRect(), window.preview_timeline_splitter.sizes(), window.basic_splitter.sizes())
        clip, outfit, pose = window._clip, deepcopy(window._outfit), deepcopy(window._pose_outfit)
        session_bytes = window.session_store.path.read_bytes()
        page_generation, template_generation = window._pose_page_generation, window._pose_template_generation
        window.show_pose_outfit_template()
        self.wait(lambda: not window._workers)
        panel = window.pose_template_panel
        self.assertFalse(panel.isWindow())
        self.assertNotIsInstance(panel, QDialog)
        self.assertIs(panel.parentWidget(), window.centralWidget())
        self.assertIs(panel.window(), window)
        timeline_rect = window.timeline.rect().translated(window.timeline.mapTo(window.centralWidget(), window.timeline.rect().topLeft()))
        self.assertTrue(panel.geometry().intersects(timeline_rect))
        self.assertEqual(before, (window.timeline.geometry().getRect(), window.preview_timeline_splitter.sizes(), window.basic_splitter.sizes()))
        self.assertIs(window._clip, clip)
        self.assertEqual(window.current_position_ms, 1375)
        self.assertFalse(window.is_playing)
        self.assertEqual(window.pose_browser.selected_index, 29)
        self.assertEqual((window._outfit, window._pose_outfit), (outfit, pose))
        self.assertEqual(window.session_store.path.read_bytes(), session_bytes)
        self.assertEqual((window._pose_page_generation, window._pose_template_generation), (page_generation, template_generation))
        self.assertTrue(service.preview_calls)
        self.assertTrue(all(call[2] == (0,) for call in service.preview_calls))
        for key in panel.visible_keys():
            item = panel._items[key]
            if item.flags() & Qt.ItemFlag.ItemIsEnabled:
                self.assertEqual(item.data(STATUS_ROLE), "ready")
            else:
                self.assertEqual(item.data(STATUS_ROLE), "unresolved")
        panel.close()
        window.play()
        window.show_pose_outfit_template()
        self.wait(lambda: not window._workers)
        self.assertTrue(window.is_playing)
        self.assertGreaterEqual(window.current_position_ms, 1375)

    def test_escape_closes_from_name_list_and_underlying_pose_then_resize_stays_inside(self):
        window = self.window()
        for focus in ("name", "list", "pose"):
            window.show_pose_outfit_template()
            panel = window.pose_template_panel
            target = panel.name_edit if focus == "name" else panel.options if focus == "list" else window.pose_browser.tiles[0]
            target.setFocus()
            QTest.keyClick(target, Qt.Key.Key_Escape)
            self.assertFalse(panel.isVisible())
        window.show_pose_outfit_template()
        for width, height in ((1100, 650), (1440, 900), (1366, 768)):
            window.resize(width, height)
            self.app.processEvents()
            self.assertTrue(window.centralWidget().rect().contains(window.pose_template_panel.geometry()))
        window.pose_template_panel.close()
        self.assertFalse(window.pose_template_panel.isVisible())

    def test_only_visible_rows_render_and_scroll_keeps_preview_workers_and_cache_bounded(self):
        service = OverlayService()
        window = self.window(service)
        self.add_presets(window, 60)
        window.show_pose_outfit_template()
        self.wait(lambda: not window._workers)
        panel = window.pose_template_panel
        self.assertLessEqual(len(service.preview_calls), len(panel.visible_keys()))
        self.assertIsNone(panel.options.item(30).data(PREVIEW_ROLE))
        self.assertEqual(panel.options.count(), 63)  # base, unresolved job, current, 60 saved.
        for row in (15, 30, 45, panel.options.count() - 1):
            panel.options.scrollToItem(panel.options.item(row))
            self.wait(lambda: not window._workers and panel.options.item(row).data(STATUS_ROLE) == "ready")
        self.assertLessEqual(service.peak_previews, 1)
        self.assertLessEqual(len(window._pose_option_cache), 12)
        self.assertLess(len(service.preview_calls), panel.options.count())

    def test_close_reopen_and_job_change_ignore_cancelled_previews(self):
        service = OverlayService()
        window = self.window(service)
        service.hold_previews = True
        window.show_pose_outfit_template()
        self.wait(service.preview_entered.is_set)
        window.pose_template_panel.close()
        window.show_pose_outfit_template()
        window.job_combo.setCurrentIndex(-1)
        service.preview_gate.set()
        self.wait(lambda: not window._workers)
        self.assertFalse(window.pose_template_panel.isVisible())
        self.assertEqual(window._pose_option_cache, {})
        self.assertLessEqual(service.peak_previews, 1)

    def test_renaming_existing_template_saves_without_gallery_rebuild_and_option_selection_is_temporary(self):
        service = OverlayService()
        window = self.window(service)
        self.assertTrue(window._save_pose_outfit_template("current", label="原名稱"))
        self.wait(lambda: not window._workers)
        generation, seen = window._pose_page_generation, set(window._pose_seen_indices)
        outfit, pose = deepcopy(window._outfit), deepcopy(window._pose_outfit)
        window.show_pose_outfit_template()
        self.wait(lambda: not window._workers)
        panel = window.pose_template_panel
        panel.options.setCurrentItem(panel._items[("base", "")])
        panel.options.setCurrentItem(panel._items[("existing", "")])
        self.assertEqual((window._outfit, window._pose_outfit), (outfit, pose))
        panel.name_edit.setFocus()
        panel.name_edit.selectAll()
        QTest.keyClicks(panel.name_edit, "Renamed pose outfit")
        QTest.mouseClick(panel.save_button, Qt.MouseButton.LeftButton)
        self.assertFalse(panel.isVisible())
        self.assertEqual((window._pose_page_generation, window._pose_seen_indices), (generation, seen))
        template = states.pose_outfit_template(window._session, "fixture-source", "archer", window._job.id)
        self.assertEqual(template.label, "Renamed pose outfit")


if __name__ == "__main__":
    unittest.main()
