"""v0.5 reader layout, real painting order, bounded browsing and outfit overlays."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import tempfile
import threading
import time
import unittest

from PIL import Image
from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from test_ui import pixels, studio_catalog
from test_ui_v04 import GalleryService
from dfo_reader import wardrobe_state as states
from dfo_reader.contracts import Action, CatalogSnapshot, Character, Clip, Frame, Job, Layer, PoseTable, ThumbnailCell
from dfo_reader.ui import MainWindow


class PreviewService(GalleryService):
    def __init__(self):
        super().__init__()
        self.single_calls = []
        self.page_options = []
        self.logo_calls = []
        self.block_pose = None
        self.pose_entered = threading.Event()
        self.pose_gate = threading.Event()
        self.fail_indices = set()

    def render_overlay(self, character_id, outfit, apply_outfit, keep_hair):
        result = deepcopy(outfit if outfit is not None else self.wardrobe(character_id).default_outfit)
        if not apply_outfit:
            for slot, choice in result.items():
                choice["enabled"] = slot == "skin" or (slot == "hair" and keep_hair)
        return result

    def load_pose(self, character_id, body_sheet_id, image_index, progress=None, *, outfit=None,
                  apply_outfit=True, keep_hair=False):
        self.single_calls.append((character_id, body_sheet_id, image_index, apply_outfit, keep_hair))
        if image_index == self.block_pose:
            self.pose_entered.set()
            while not self.pose_gate.wait(.005):
                if progress:
                    progress("讀取單張原始姿勢")
        if image_index in self.fail_indices:
            raise ValueError("此來源索引格式未支援")
        overlay = self.render_overlay(character_id, outfit, apply_outfit, keep_hair)
        result = super().load_pose(character_id, body_sheet_id, image_index, progress, outfit=overlay)
        if image_index % 2:
            # A different crop/offset must not change the view transform.
            result.frames[0].layers = (Layer("body", pixels("#507090", (28, 52)), -14, -46),) + result.frames[0].layers[1:]
        return result

    def pose_page(self, character_id, body_sheet_id, page=0, page_size=16, progress=None, *,
                  outfit=None, apply_outfit=True, keep_hair=False):
        self.page_options.append((apply_outfit, keep_hair))
        return super().pose_page(character_id, body_sheet_id, page, page_size, progress,
                                 outfit=self.render_overlay(character_id, outfit, apply_outfit, keep_hair))

    def outfit_standing_thumbnail(self, character_id, outfit=None, progress=None):
        self.logo_calls.append(deepcopy(outfit))
        image = Image.new("RGBA", (80, 96))
        for layer in self._layers(character_id, 0, outfit):
            image.alpha_composite(layer.image, (40 + int(layer.x), 75 + int(layer.y)))
        return ThumbnailCell("outfit", "完整站姿", image, icon_kind="outfit_standing")


class LazyService(PreviewService):
    IDS = ("archer", "atfighter", "gunner", "atgunner", "mage")

    def __init__(self):
        super().__init__()
        self.ensure_calls = []
        self.ready = {}
        self.block_character = None
        self.character_entered = threading.Event()
        self.character_gate = threading.Event()
        self.paint_proof = False

    def open_source(self, root, progress=None):
        return CatalogSnapshot(root, tuple(Character(character_id, character_id, loaded=False) for character_id in self.IDS),
                               source_key="fixture-source")

    def ensure_character(self, character_id, progress=None):
        self.ensure_calls.append((character_id, self.paint_proof))
        if character_id == self.block_character:
            self.character_entered.set()
            while not self.character_gate.wait(.005):
                if progress:
                    progress("準備角色目錄")
        character = Character(character_id, character_id, (
            Job(f"{character_id}:base", "基礎來源", (Action("skill", "系統技能"),)),
            Job(f"{character_id}:other", "其他職業", (Action("skill", "系統技能"),)),
        ))
        self.ready[character_id] = character
        return character


class StudioV05Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.windows = []
        self.services = []

    def tearDown(self):
        for service in self.services:
            service.pose_gate.set()
            if hasattr(service, "character_gate"):
                service.character_gate.set()
        for window in self.windows:
            window.close()
        deadline = time.monotonic() + 2
        while any(window._workers for window in self.windows) and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(5)
        self.temporary.cleanup()

    def wait(self, predicate, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        self.fail("介面狀態未在測試期限內完成")

    def window(self, service=None, *, scan=False, settings_name=None, show=True):
        service = service or PreviewService()
        self.services.append(service)
        path = Path(self.temporary.name) / (settings_name or f"window-{len(self.windows)}.ini")
        window = MainWindow(service, root="fixture", auto_scan=False,
                            settings=QSettings(str(path), QSettings.IniFormat))
        self.windows.append(window)
        if show:
            window.show()
        if scan:
            window.scan()
        elif not isinstance(service, LazyService):
            window._scan_complete(0, studio_catalog())
            self.wait(lambda: window._clip is not None and not window._workers)
        return window

    def test_embedded_products_two_groups_per_row_and_nine_slots_below(self):
        window = self.window()
        window.open_wardrobe_slot("coat")
        self.wait(lambda: window.wardrobe_picker._total_pages > 0 and not window._workers)
        picker = window.wardrobe_picker
        self.assertNotIsInstance(picker, QDialog)
        self.assertEqual(len(picker.tiles), 32)
        self.assertEqual(picker.product_grid.getItemPosition(8)[:2], (1, 0))
        self.assertEqual([tile.property("group_id") for tile in picker.tiles[:8]], ["style:0"] * 4 + ["style:1"] * 4)
        self.assertTrue(picker.isAncestorOf(picker.tiles[0]))
        self.assertLess(picker.mapTo(window, picker.rect().bottomLeft()).y(),
                        window.wardrobe_panel.slot_buttons["hair"].mapTo(window, window.wardrobe_panel.slot_buttons["hair"].rect().topLeft()).y())
        self.assertEqual(window.wardrobe_panel.slot_buttons["skin"].text(), "皮膚")
        self.assertIn("身體／皮膚", window.wardrobe_panel.slot_buttons["skin"].toolTip())

    def test_layout_fits_small_windows_and_vertical_view_popup_stays_on_screen(self):
        window = self.window()
        for width, height in ((1440, 900), (1366, 768)):
            window.resize(width, height)
            self.app.processEvents()
            self.assertEqual((window.width(), window.height()), (width, height))
            self.assertGreater(window.preview.width(), 300)  # Independent pose column uses part of the width.
            self.assertGreater(window.preview.height(), 330)
            self.assertEqual(window.character_combo.mapTo(window, window.character_combo.rect().topLeft()).y(),
                             window.job_combo.mapTo(window, window.job_combo.rect().topLeft()).y())
            self.assertEqual(len(window.pose_browser.tiles), 32)
        window.resize(1440, 900)
        self.app.processEvents()
        self.assertGreaterEqual(window.wardrobe_scroll.viewport().height(), window.wardrobe_panel.height())
        window._show_view_controls()
        self.app.processEvents()
        self.assertTrue(window.view_button.screen().availableGeometry().contains(window.view_controls.geometry()))
        self.assertEqual(window.clothes_check.parentWidget(), window.view_controls)
        self.assertEqual(window.zoom_combo.parentWidget(), window.view_controls)

    def test_action_pose_splitter_restores_user_size(self):
        window = self.window(settings_name="layout.ini")
        window.basic_splitter.setSizes([235, 390])
        self.app.processEvents()
        previous = window.basic_splitter.sizes()
        window.close()
        restored = self.window(settings_name="layout.ini")
        self.app.processEvents()
        self.assertLess(abs(restored.basic_splitter.sizes()[0] - previous[0]), 3)

    def test_pose_outfit_and_hair_are_independent_overlays_and_do_not_save_naked_state(self):
        service = PreviewService()
        window = self.window(service)
        window._choose_wardrobe_item("pants", "archer:pants:1")
        self.wait(lambda: not window._workers)
        original = deepcopy(window._wardrobe_state)
        window._gallery_pose_selected(window.pose_browser.table_id, 0)
        self.wait(lambda: window._source_kind == "slice" and not window._workers)
        self.assertIn("coat", [layer.name for layer in window._frames[0].layers])
        window.pose_browser.apply_outfit_check.setChecked(False)
        self.wait(lambda: not window._workers)
        self.assertEqual([layer.name for layer in window._frames[0].layers], ["body"])
        window.pose_browser.keep_hair_check.setChecked(True)
        self.wait(lambda: not window._workers)
        self.assertEqual([layer.name for layer in window._frames[0].layers], ["body", "hair"])
        window.pose_browser.apply_outfit_check.setChecked(True)
        self.wait(lambda: not window._workers)
        self.assertIn("pants", [layer.name for layer in window._frames[0].layers])
        self.assertEqual(window._wardrobe_state, original)
        window._flush_wardrobe_state()
        saved = states.SessionStateStore(window.session_store.path).load()
        self.assertEqual(next(state for state in saved.characters if state.character_id == "archer"), original)
        self.assertEqual(service.page_options[-1], (True, True))

    def test_autobrowse_keeps_native_time_unknown_and_camera_fixed_for_different_crops(self):
        service = PreviewService()
        window = self.window(service)
        window._gallery_pose_selected(window.pose_browser.table_id, 0)
        self.wait(lambda: not window._workers)
        scale, origin = window.preview.camera_scale, window.preview.scene_origin()
        window.pose_browser.autoplay_button.setChecked(True)
        self.wait(lambda: window._frames and window._frames[0].image_index == 3)
        self.assertEqual(window.preview.camera_scale, scale)
        self.assertEqual(window.preview.scene_origin(), origin)
        self.assertEqual(len(window._frames), 1)
        self.assertIsNone(window._frames[0].duration_ms)
        self.assertEqual(window._clip.sequence_source, "image_slice")
        self.assertIn("姿勢自動巡覽", window.mode_summary.text())
        self.assertFalse(window.play_button.isEnabled())
        window.pose_browser.stop_autoplay()
        self.wait(lambda: not window._workers)
        count = len(service.single_calls)
        QTest.qWait(240)
        self.app.processEvents()
        self.assertEqual(len(service.single_calls), count)
        self.assertFalse(window._pose_browse_timer.isActive())

    def test_autobrowse_retains_empty_and_unsupported_indices_and_can_continue(self):
        service = PreviewService()
        service.fail_indices.add(35)
        window = self.window(service)
        window._gallery_pose_selected(window.pose_browser.table_id, 34)
        self.wait(lambda: not window._workers)
        window.pose_browser.autoplay_button.setChecked(True)
        self.wait(lambda: window._clip is not None and window._frames and window._frames[0].image_index == 36)
        self.assertEqual(window._frames[0].layers, ())
        self.wait(lambda: any(call[2] == 0 for call in service.single_calls))
        window.pose_browser.stop_autoplay()
        indices = [call[2] for call in service.single_calls]
        self.assertIn(35, indices)
        self.assertIn(36, indices)
        self.assertLess(indices.index(35), indices.index(36))

    def test_stop_and_character_change_cancel_pending_pose_without_stale_frame(self):
        service = PreviewService()
        service.block_pose = 1
        window = self.window(service)
        window._gallery_pose_selected(window.pose_browser.table_id, 0)
        self.wait(lambda: not window._workers)
        window.pose_browser.autoplay_button.setChecked(True)
        self.wait(service.pose_entered.is_set)
        window.pose_browser.stop_autoplay()
        self.wait(lambda: not window._workers)
        self.assertEqual(window._frames[0].image_index, 0)
        service.block_pose = None
        window.character_combo.setCurrentIndex(1)
        self.wait(lambda: window._clip is not None and not window._workers)
        self.assertEqual(window._character_id(), "fighter")
        self.assertFalse(window._pose_browsing)
        self.assertFalse(window._pose_browse_timer.isActive())

    def test_saved_outfit_menu_has_composited_logo_name_below_and_editable_timestamp(self):
        service = PreviewService()
        window = self.window(service)
        self.assertRegex(window.wardrobe_panel.preset_name.text(), r"^\d{4}-\d{2}-\d{2} ")
        window.wardrobe_panel.preset_name.setText("可修改名稱")
        window.save_outfit_preset(window.wardrobe_panel.preset_name.text())
        window.save_outfit_preset("")
        window.save_outfit_preset("")
        self.wait(lambda: not window._workers)
        presets = window._session.wardrobe_presets
        self.assertEqual(len(presets), 3)
        self.assertEqual(len({preset.id for preset in presets}), 3)
        self.assertEqual(presets[0].label, "可修改名稱")
        gallery = window.wardrobe_panel.preset_gallery
        tile = gallery.tiles[presets[0].id]
        self.assertFalse(tile.icon().isNull())
        self.assertEqual(tile.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.assertEqual(tile.text(), "可修改名稱")
        self.assertTrue(service.logo_calls)
        self.assertTrue(service.logo_calls[0]["pants"]["enabled"])
        QTest.mouseClick(window.pose_browser.saved_outfits_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(window.pose_template_dialog.isVisible())
        self.assertTrue(any("已存搭配：可修改名稱" in window.pose_template_choices.item(index).text()
                            for index in range(window.pose_template_choices.count())))
        window.pose_template_dialog.close()
        window.wardrobe_panel.show_presets()
        self.assertTrue(gallery.isVisible())

    def test_last_character_renders_actual_pixels_before_blocked_background_preload(self):
        service = LazyService()
        service.block_character = "atfighter"
        path = Path(self.temporary.name) / "wardrobe-session.json"
        store = states.SessionStateStore(path)
        store.load()
        store.save(states.SessionState().upsert_source(states.SourcePreferences("fixture-source", last_character_id="gunner")))
        window = self.window(service)
        capturing = False
        def capture_actual_paint():
            nonlocal capturing
            if service.paint_proof or capturing:
                return
            capturing = True
            snapshot = window.preview.grab().toImage()
            point = window.preview.scene_origin() + QPointF(-7, -15) * window.preview.camera_scale
            service.paint_proof = snapshot.pixelColor(round(point.x()), round(point.y())).name() == "#507090"
            capturing = False
        window.preview.framePainted.connect(capture_actual_paint)
        window.scan()
        self.wait(lambda: service.character_entered.is_set() and window._first_frame_painted)
        self.assertTrue(service.paint_proof, "必須從實際預覽截圖取得角色像素，不能只看signal")
        self.assertEqual(service.ensure_calls[0][0], "gunner")
        self.assertTrue(all(painted for _, painted in service.ensure_calls[1:]))
        self.assertTrue(window.preview.has_pixels)
        self.assertEqual(window._character_id(), "gunner")
        self.assertFalse(service.character_gate.is_set())
        self.assertTrue(window.job_combo.isEnabled())
        self.assertEqual(set(character_id for character_id, box in window._preload_boxes.items() if box.isChecked()),
                         {"archer", "atfighter", "gunner", "atgunner"})
        # A user selection takes precedence while an unrelated preload is blocked.
        mage_index = next(i for i in range(window.character_combo.count()) if window.character_combo.itemData(i).id == "mage")
        window.character_combo.setCurrentIndex(mage_index)
        self.wait(lambda: window._character_id() == "mage" and window._clip is not None)
        self.assertIn("mage", [character_id for character_id, _ in service.ensure_calls])
        self.assertFalse(service.character_gate.is_set())

    def test_preload_does_not_begin_while_window_has_no_painted_frame(self):
        service = LazyService()
        window = self.window(service, show=False)
        window.scan()
        self.wait(lambda: window._clip is not None and not window._character_worker)
        QTest.qWait(80)
        self.app.processEvents()
        self.assertFalse(window._first_frame_painted)
        self.assertEqual([character_id for character_id, _ in service.ensure_calls], ["archer"])
        window.show()
        self.wait(lambda: window._first_frame_painted and len(service.ensure_calls) > 1)

    def test_checked_preload_subset_and_last_character_survive_restart(self):
        service = LazyService()
        window = self.window(service, scan=True)
        self.wait(lambda: window._clip is not None and not window._workers)
        window._preload_boxes["atfighter"].setChecked(False)
        window._preload_boxes["mage"].setChecked(True)
        gunner = next(i for i in range(window.character_combo.count()) if window.character_combo.itemData(i).id == "gunner")
        window.character_combo.setCurrentIndex(gunner)
        self.wait(lambda: window._character_id() == "gunner" and window._clip is not None and not window._workers)
        window.close()
        restarted_service = LazyService()
        restarted = self.window(restarted_service, scan=True)
        self.wait(lambda: restarted._clip is not None and not restarted._workers)
        self.assertEqual(restarted_service.ensure_calls[0][0], "gunner")
        self.assertFalse(restarted._preload_boxes["atfighter"].isChecked())
        self.assertTrue(restarted._preload_boxes["mage"].isChecked())
        self.assertNotIn("atfighter", [character_id for character_id, _ in restarted_service.ensure_calls])

    def test_switching_table_cancels_pending_browse_frame_and_stops_timer(self):
        class TwoTables(PreviewService):
            def pose_library(self, character_id):
                return super().pose_library(character_id) + (PoseTable(f"{character_id}.npk::other.img", "other.img", 37),)
        service = TwoTables()
        window = self.window(service)
        window._gallery_pose_selected(window.pose_browser.table_id, 0)
        self.wait(lambda: not window._workers)
        service.block_pose = 1
        window.pose_browser.autoplay_button.setChecked(True)
        self.wait(service.pose_entered.is_set)
        window.pose_browser.table_combo.setCurrentIndex(1)
        self.wait(lambda: not window._workers)
        self.assertFalse(window._pose_browsing)
        self.assertFalse(window._pose_browse_timer.isActive())
        service.block_pose = None
        window._gallery_pose_selected(window.pose_browser.table_id, 2)
        self.wait(lambda: not window._workers)
        self.assertEqual(window._clip.body_sheet_id, "archer.npk::other.img")
        self.assertEqual(window._frames[0].image_index, 2)

    def test_changing_job_preserves_explicit_outfit(self):
        service = LazyService()
        window = self.window(service, scan=True)
        self.wait(lambda: window._clip is not None and window._wardrobe_state is not None)
        window._choose_wardrobe_item("pants", "archer:pants:17")
        window._toggle_wardrobe_slot("pants")
        self.wait(lambda: not window._workers)
        original = deepcopy(window._wardrobe_state.slots["pants"])
        window.job_combo.setCurrentIndex(1)
        self.wait(lambda: window._clip is not None and not window._workers)
        self.assertEqual(window._wardrobe_state.slots["pants"], original)


if __name__ == "__main__":
    unittest.main()
