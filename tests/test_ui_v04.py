"""v0.4 interaction checks: gestures, durable state, lazy pages, and camera isolation."""
from __future__ import annotations
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import tempfile
import threading
import time
import unittest

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import test_ui as fixtures
from dfo_reader import action_projects as projects, wardrobe_state as states
from dfo_reader.contracts import Action, Choice, Clip, Frame, Layer, PoseTable, ThumbnailCell, ThumbnailPage, Wardrobe, WardrobeItem, WardrobeSlot
from dfo_reader.ui import MainWindow


class GalleryService(fixtures.StudioService):
    def __init__(self):
        super().__init__()
        self.pose_calls = []
        self.wardrobe_calls = []

    def wardrobe(self, character_id):
        slots = []
        for slot in states.SLOTS:
            items = tuple(WardrobeItem(f"{character_id}:{slot}:{index}", f"source_{slot}_{index}", "fixture.npk",
                                      (f"{slot}{index}.img",), (f"fixture.npk::{slot}{index}.img",))
                          for index in range(18) if index != 2)
            slots.append(WardrobeSlot(slot, slot, items, items[0].id))
        outfit = {slot.id: {"enabled": slot.id in ("skin", "pants", "coat", "hair", "shoes"),
                            "item_id": None if slot.id == "skin" else slot.default_item_id} for slot in slots}
        return Wardrobe(character_id, tuple(slots), outfit, source_key="fixture-source")

    def pose_library(self, character_id):
        return (PoseTable(f"{character_id}.npk::body.img", "body.img", 37),)

    def _layers(self, character_id, index, outfit=None):
        choices = outfit if outfit is not None else self.wardrobe(character_id).default_outfit
        result = [Layer("body", fixtures.pixels("#507090", (16, 32)), -8, -32)]
        for slot, colors, y in (("pants", ("#b84040", "#2868bf"), -12), ("coat", ("#3c9868", "#bd9540"), -24),
                                ("hair", ("#b4a34a", "#603a8c"), -32)):
            choice = choices.get(slot, {})
            if choice.get("enabled") and choice.get("item_id") is not None:
                item = int(choice["item_id"].rsplit(":", 1)[-1])
                result.append(Layer(slot, fixtures.pixels(colors[item % 2], (8, 7)), -4, y, "clothes", f"fixture::{slot}{item}.img"))
        return tuple(result)

    def wardrobe_thumbnails(self, character_id, selections, progress=None):
        return {slot: ThumbnailCell(slot, str(choice["item_id"]), fixtures.pixels("#b84040"),
                    item_id=choice["item_id"], source_paths=("fixture.npk::actual_component.img",))
                for slot, choice in selections.items()}

    def wardrobe_item_location(self, character_id, slot_id, item_id, progress=None, *, page_size=32):
        index = int(item_id.rsplit(":", 1)[-1])
        return index // page_size, index % page_size

    def wardrobe_page(self, character_id, slot_id, page=0, page_size=16, progress=None):
        self.wardrobe_calls.append((character_id, slot_id, page))
        cells = []
        for index in range(page * page_size, page * page_size + page_size):
            present = index < 18 and index != 2
            item_id = f"{character_id}:{slot_id}:{index}" if present else None
            cells.append(ThumbnailCell(str(index), f"source_{slot_id}_{index}" if present else "",
                fixtures.pixels("#387ea1") if present else None, "ok" if present else "empty",
                item_id=item_id, group_id=f"style:{index // 4}", color_id=index % 4))
        return ThumbnailPage(tuple(cells), page, page_size, 17, 5, (18 + page_size - 1) // page_size)

    def pose_page(self, character_id, body_sheet_id, page=0, page_size=8, progress=None, *, outfit=None):
        self.pose_calls.append((body_sheet_id, page, page_size))
        cells = tuple(ThumbnailCell(str(index), str(index), None if index == 36 else fixtures.pixels("#507090", (16, 32)),
                    "empty" if index == 36 else "ok", image_index=index)
                    for index in range(page * page_size, min(37, (page + 1) * page_size)))
        return ThumbnailPage(cells, page, page_size, 37, 10, (37 + page_size - 1) // page_size)

    def load_pose(self, character_id, body_sheet_id, image_index, progress=None, *, outfit=None):
        clip = super().load_pose(character_id, body_sheet_id, image_index, progress, outfit=outfit)
        if image_index == 36:
            clip.frames[0].layers = ()
        return clip


class StudioV04Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.close()
        self.app.processEvents()
        self.temporary.cleanup()

    def wait(self, window, predicate=lambda: True):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate() and not window._workers:
                return
            QTest.qWait(5)
        self.fail(window.edit_status.text())

    def window(self, service=None):
        window = MainWindow(service or GalleryService(), auto_scan=False,
            settings=QSettings(str(Path(self.temporary.name) / f"settings-{len(self.windows)}.ini"), QSettings.IniFormat))
        self.windows.append(window)
        window.show()
        window.activateWindow()
        window._scan_complete(0, fixtures.studio_catalog())
        self.wait(window, lambda: window._clip is not None)
        return window

    def right_double(self, button):
        QTest.mouseClick(button, Qt.MouseButton.RightButton)
        QTest.mouseDClick(button, Qt.MouseButton.RightButton)
        QTest.mouseRelease(button, Qt.MouseButton.RightButton)
        self.app.processEvents()

    def test_hidden_choice_default_stash_survives_restart_and_left_click_locates_it(self):
        window = self.window()
        initial_button = window.wardrobe_panel.slot_buttons["pants"]
        QTest.mouseClick(initial_button, Qt.MouseButton.RightButton)
        QTest.qWait(QApplication.doubleClickInterval() + 60)
        self.wait(window)
        self.assertFalse(window._wardrobe_state.slots["pants"].enabled)
        self.right_double(initial_button)
        self.wait(window)
        self.assertTrue(window._wardrobe_state.slots["pants"].enabled)
        window._choose_wardrobe_item("pants", "archer:pants:17")
        self.wait(window)
        button = window.wardrobe_panel.slot_buttons["pants"]
        QTest.mouseClick(button, Qt.MouseButton.RightButton)
        self.assertTrue(window._wardrobe_state.slots["pants"].enabled)
        QTest.qWait(QApplication.doubleClickInterval() + 60)
        self.wait(window)
        self.assertFalse(window._wardrobe_state.slots["pants"].enabled)
        self.assertEqual(window._wardrobe_state.slots["pants"].item_id, "archer:pants:17")
        self.right_double(button)
        self.wait(window)
        current = window._wardrobe_state.slots["pants"]
        self.assertTrue(current.default_active)
        self.assertTrue(current.enabled)
        self.assertEqual(current.previous_item_id, "archer:pants:17")
        self.assertFalse(current.previous_enabled)
        QTest.qWait(QApplication.doubleClickInterval() + 60)
        self.assertTrue(window._wardrobe_state.slots["pants"].enabled)
        window.save_outfit_preset("含隱藏還原狀態")
        self.assertEqual(window._session.wardrobe_presets[0].state.slots["pants"], current)
        window.close()
        reloaded = self.window()
        self.assertTrue(reloaded._wardrobe_state.slots["pants"].default_active)
        self.right_double(reloaded.wardrobe_panel.slot_buttons["pants"])
        self.wait(reloaded)
        restored = reloaded._wardrobe_state.slots["pants"]
        self.assertEqual(restored.item_id, "archer:pants:17")
        self.assertFalse(restored.enabled)
        QTest.qWait(QApplication.doubleClickInterval() + 60)
        self.assertFalse(reloaded._wardrobe_state.slots["pants"].enabled)
        QTest.mouseClick(reloaded.wardrobe_panel.slot_buttons["pants"], Qt.MouseButton.LeftButton)
        self.wait(reloaded, lambda: reloaded.wardrobe_picker.page == 0)
        self.assertEqual(reloaded.wardrobe_picker.tiles[17].property("item_id"), "archer:pants:17")
        self.assertTrue(all(tile.text() == "" for tile in reloaded.wardrobe_picker.tiles))

    def test_independent_pending_clicks_flush_before_character_change_and_close(self):
        window = self.window()
        pants, hair = (window.wardrobe_panel.slot_buttons[slot] for slot in ("pants", "hair"))
        QTest.mouseClick(pants, Qt.MouseButton.RightButton)
        QTest.mouseClick(hair, Qt.MouseButton.RightButton)
        self.assertTrue(pants.pending_single_click and hair.pending_single_click)
        window.character_combo.setCurrentIndex(1)
        self.wait(window, lambda: window._character_id() == "fighter" and window._clip is not None)
        archived = next(state for state in window._session.characters if state.character_id == "archer")
        self.assertFalse(archived.slots["pants"].enabled)
        self.assertFalse(archived.slots["hair"].enabled)
        self.assertTrue(window._wardrobe_state.slots["pants"].enabled)
        QTest.mouseClick(window.wardrobe_panel.slot_buttons["pants"], Qt.MouseButton.RightButton)
        window.close()
        saved = states.SessionStateStore(window.session_store.path).load()
        fighter = next(state for state in saved.characters if state.character_id == "fighter")
        self.assertFalse(fighter.slots["pants"].enabled)
        self.assertEqual(fighter.slots["pants"].item_id, "fighter:pants:0")

    def test_embedded_picker_has_32_icon_cells_and_explicit_new_choice_clears_stash(self):
        window = self.window()
        window._choose_wardrobe_item("pants", "archer:pants:17")
        window._toggle_wardrobe_slot("pants")
        window._toggle_wardrobe_default("pants")
        self.wait(window)
        window.open_wardrobe_slot("pants")
        self.wait(window, lambda: window.wardrobe_picker._total_pages == 1)
        picker = window.wardrobe_picker
        self.assertEqual(len(picker.tiles), 32)
        self.assertFalse(picker.tiles[2].isEnabled())
        self.assertTrue(all(tile.text() == "" for tile in picker.tiles))
        self.assertEqual([tile.property("group_id") for tile in picker.tiles[:4]], ["style:0"] * 4)
        QTest.mouseClick(picker.tiles[5], Qt.MouseButton.LeftButton)
        self.wait(window)
        slot = window._wardrobe_state.slots["pants"]
        self.assertEqual(slot.item_id, "archer:pants:5")
        self.assertTrue(slot.enabled)
        self.assertFalse(slot.default_active)
        self.assertFalse(slot.has_previous)

    def test_pose_gallery_lazy_last_page_empty_index_and_larger_view(self):
        service = GalleryService()
        window = self.window(service)
        self.assertEqual([page for _, page, _ in service.pose_calls], [0, 1])
        gallery = window.pose_browser
        gallery.index_jump.setValue(36)
        QTest.keyClick(gallery.index_jump, Qt.Key.Key_Return)
        self.wait(window, lambda: gallery.page == 36 // gallery.PAGE_SIZE and window._clip.sequence_source == "image_slice")
        self.assertEqual([page for _, page, _ in service.pose_calls], [0, 1])
        position = 36 % gallery.PAGE_SIZE
        self.assertEqual(gallery.tiles[position].property("image_index"), 36)
        self.assertTrue(gallery.tiles[position].isEnabled())
        self.assertTrue(gallery.tiles[position].icon().isNull())
        self.assertFalse(gallery.tiles[position + 1].isEnabled())
        self.assertEqual(window._frames[0].image_index, 36)
        self.assertFalse(window.play_button.isEnabled())
        compact_width = gallery.tiles[0].width()
        gallery.toggle_expanded()
        self.app.processEvents()
        self.assertGreater(gallery.tiles[0].width(), compact_width)
        self.assertIsNotNone(gallery._expanded_dialog)
        gallery._expanded_dialog.close()
        self.app.processEvents()
        self.assertIsNone(gallery._expanded_dialog)
        self.assertLessEqual(abs(gallery.tiles[0].width() - compact_width), 1)

    def test_wheel_anchor_pan_and_outfit_reload_change_camera_only(self):
        window = self.window()
        preview = window.preview
        window.select_frame(1)
        source = window._clip
        original = [(layer.x, layer.y) for frame in source.frames for layer in frame.layers]
        anchor = QPointF(190, 105)
        world_before = (anchor - preview.scene_origin()) / preview.camera_scale
        wheel = QWheelEvent(anchor, anchor, QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(preview, wheel)
        world_after = (anchor - preview.scene_origin()) / preview.camera_scale
        self.assertAlmostEqual(world_before.x(), world_after.x())
        self.assertAlmostEqual(world_before.y(), world_after.y())
        self.assertEqual(window.current_frame_index, 1)
        origin = preview.scene_origin()
        QTest.mousePress(preview, Qt.MouseButton.RightButton, pos=QPoint(200, 120))
        move = QMouseEvent(QEvent.Type.MouseMove, QPointF(248, 156), QPointF(248, 156),
                          Qt.MouseButton.NoButton, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(preview, move)
        QTest.mouseRelease(preview, Qt.MouseButton.RightButton, pos=QPoint(248, 156))
        self.assertAlmostEqual(preview.scene_origin().x() - origin.x(), 48)
        self.assertAlmostEqual(preview.scene_origin().y() - origin.y(), 36)
        self.assertEqual([(layer.x, layer.y) for frame in source.frames for layer in frame.layers], original)
        scale, center = preview.camera_scale, preview.camera_center
        window._choose_wardrobe_item("pants", "archer:pants:1")
        self.wait(window)
        self.assertEqual(preview.camera_scale, scale)
        self.assertEqual(preview.camera_center, center)
        preview.set_zoom(None)
        self.assertFalse(preview.has_manual_view)
        self.assertEqual(preview.camera_center, preview.character_bounds.center())

    def test_corrupt_session_is_not_overwritten_by_autosave(self):
        path = Path(self.temporary.name) / "wardrobe-session.json"
        path.write_bytes(b'{"corrupt":')
        window = self.window()
        window._choose_wardrobe_item("pants", "archer:pants:1")
        self.wait(window)
        window.close()
        self.assertEqual(path.read_bytes(), b'{"corrupt":')
        self.assertNotIn("已自動保存", window.wardrobe_panel.save_status.text())

    def test_legacy_custom_preset_first_double_click_restores_default_and_preserves_actions(self):
        service = GalleryService()
        outfit = service.wardrobe("archer").default_outfit
        outfit["pants"] = {"enabled": False, "item_id": "archer:pants:17"}
        preset = projects.new_outfit_preset("archer", "舊搭配", outfit)
        path = Path(self.temporary.name) / "local-library.json"
        library = projects.LocalLibraryStore(path)
        library.load()
        library.save(projects.LocalLibrary(presets=(preset,)))
        original = path.read_bytes()
        window = self.window(service)
        self.assertEqual(window._wardrobe_state.slots["pants"].item_id, "archer:pants:0")
        window.wardrobe_panel.preset_combo.setCurrentIndex(1)
        self.wait(window)
        self.assertEqual(window._wardrobe_state.slots["pants"].item_id, "archer:pants:17")
        self.assertFalse(window._wardrobe_state.slots["pants"].enabled)
        self.right_double(window.wardrobe_panel.slot_buttons["pants"])
        self.wait(window)
        self.assertEqual(window._wardrobe_state.slots["pants"].item_id, "archer:pants:0")
        self.assertTrue(window._wardrobe_state.slots["pants"].enabled)
        self.right_double(window.wardrobe_panel.slot_buttons["pants"])
        self.wait(window)
        self.assertEqual(window._wardrobe_state.slots["pants"].item_id, "archer:pants:17")
        self.assertFalse(window._wardrobe_state.slots["pants"].enabled)
        window.close()
        self.assertEqual(path.read_bytes(), original)

    def test_missing_saved_source_blocks_overwrite_until_explicit_valid_replacement(self):
        service = GalleryService()
        state = states.new_character_state(service.wardrobe("archer"))
        state = states.select_item(state, "pants", "archer:pants:missing")
        state = states.toggle_default(state, "pants", service.wardrobe("archer").default_outfit["pants"])
        path = Path(self.temporary.name) / "wardrobe-session.json"
        store = states.SessionStateStore(path)
        store.load()
        store.save(states.SessionState().upsert_character(state))
        original = path.read_bytes()
        window = self.window(service)
        self.assertFalse(window._wardrobe_writable)
        self.assertEqual(window._wardrobe_state.slots["pants"].previous_item_id, "archer:pants:missing")
        window._flush_wardrobe_state()
        self.assertEqual(path.read_bytes(), original)
        window._choose_wardrobe_item("pants", "archer:pants:1")
        self.wait(window)
        self.assertTrue(window._wardrobe_writable)
        window.close()
        saved = states.SessionStateStore(path).load()
        self.assertEqual(saved.characters[0].slots["pants"].item_id, "archer:pants:1")
        reloaded = self.window(service)
        self.assertEqual(reloaded._wardrobe_state.slots["pants"].item_id, "archer:pants:1")
        self.assertTrue(reloaded._wardrobe_writable)

    def test_skill_status_and_exact_variant_switch_distinguish_recording_candidate_and_unsupported(self):
        class Skills(GalleryService):
            def skill_actions(self, character_id, job_id, progress=None, *, verify=True):
                return (Action("skill", "測試技能", "公開技能", playback_status="playable_recording", source_count=3),)

            def load_clip(self, character_id, job_id, action_id, progress=None, *, outfit=None):
                if not str(action_id).startswith("skill"):
                    return super().load_clip(character_id, job_id, action_id, progress, outfit=outfit)
                variants = (Choice("skill::recording", "實際錄製", "recording", "playable_recording"),
                            Choice("skill::candidate", "名稱候選圖表", "image_candidate", "image_candidate"),
                            Choice("skill::unsupported", "未支援錄製", "recording", "recording_unsupported", False, "格式診斷：未支援"))
                selected = "skill::recording" if action_id == "skill" else action_id
                if selected.endswith("unsupported"):
                    return Clip("未支援錄製", (), notes=("原始格式診斷：未支援",), timing_source="replay_preview",
                                sequence_source="client_replay", variants=variants, selected_variant=selected)
                sheet = self.pose_library(character_id)[0].id
                frames = (Frame(None, 0, self._layers(character_id, 0, outfit), 0,
                                source_tick=10, preview_duration_ms=80, body_sheet_id=sheet),)
                return Clip("測試技能", frames, timing_source="replay_preview",
                            sequence_source="candidate_image_sheet" if selected.endswith("candidate") else "client_replay",
                            variants=variants, selected_variant=selected, body_sheet_id=sheet)

        window = self.window(Skills())
        self.assertIn("錄製可播", window.action_list.item(0).text())
        window.show_skill_learning()
        QTest.mouseClick(window.skill_learning.tiles["skill"], Qt.MouseButton.LeftButton)
        window.skill_learning.close()
        self.wait(window, lambda: window._clip is not None and window._clip.sequence_source == "client_replay")
        self.assertTrue(window.variant_combo.isVisible())
        self.assertTrue(window.play_button.isEnabled())
        self.assertIsNone(window._frames[0].duration_ms)
        window.variant_combo.setCurrentIndex(1)
        self.wait(window, lambda: window._clip is not None and window._clip.selected_variant == "skill::candidate")
        self.assertEqual(window.variant_combo.currentData(), "skill::candidate")
        self.assertFalse(window.play_button.isEnabled())
        window.play()
        self.assertFalse(window.is_playing)
        self.assertIn("候選", window.mode_badge.text())
        window.variant_combo.setCurrentIndex(2)
        self.wait(window, lambda: window._clip is not None and window._clip.selected_variant == "skill::unsupported")
        self.assertEqual(window._frames, ())
        self.assertFalse(window.play_button.isEnabled())
        self.assertEqual(window.mode_badge.text(), "錄製未支援")
        self.assertIn("原始格式診斷", window.resource_detail.toPlainText())

    def test_normal_window_sizes_keep_time_readout_inside_the_window(self):
        window = self.window()
        for width, height in ((1366, 768), (1440, 900)):
            window.resize(width, height)
            QTest.qWait(15)
            self.app.processEvents()
            self.assertEqual((window.width(), window.height()), (width, height))
            position = window.time_label.mapTo(window, QPoint())
            self.assertLessEqual(position.x() + window.time_label.width(), width)
            self.assertGreaterEqual(window.time_label.width(), window.time_label.fontMetrics().horizontalAdvance(window.time_label.text()))

    def test_fractional_recorded_coordinates_are_preserved_through_actual_drawing(self):
        window = self.window()
        image = fixtures.pixels("#ff0000", (2, 2))
        clip = Clip("fractional", (Frame(100, 0, (Layer("body", image, 0, 0),)),
                                   Frame(100, 1, (Layer("body", image, .25, .5),))), source_viewport=(0, 0, 8, 8))
        window.set_clip(clip)
        preview = window.preview
        preview.set_zoom(4)
        preview.set_origin(False)
        preview.set_checker(False)
        origin = preview.scene_origin()
        def colored_corner():
            rendered = preview.grab().toImage()
            points = [(x, y) for y in range(int(origin.y()) - 2, int(origin.y()) + 15)
                      for x in range(int(origin.x()) - 2, int(origin.x()) + 15)
                      if rendered.pixelColor(x, y).name() == "#ff0000"]
            return min(x for x, _ in points), min(y for _, y in points)
        first = colored_corner()
        window.select_frame(1)
        self.assertEqual(preview._prepared_frame[0].x, .25)
        self.assertEqual(preview._prepared_frame[0].y, .5)
        second = colored_corner()
        self.assertEqual((second[0] - first[0], second[1] - first[1]), (1, 2))

    def test_cold_picker_read_can_be_cancelled_without_changing_the_selected_outfit(self):
        entered = threading.Event()
        gate = threading.Event()
        class Cold(GalleryService):
            slow = True
            def cold_read(self, progress):
                if self.slow:
                    entered.set()
                    while not gate.wait(.005):
                        if progress:
                            progress("正在核對來源配色")
            def wardrobe_page(self, character_id, slot_id, page=0, page_size=16, progress=None):
                self.cold_read(progress)
                return super().wardrobe_page(character_id, slot_id, page, page_size, progress)
            def wardrobe_item_location(self, character_id, slot_id, item_id, progress=None):
                self.cold_read(progress)
                return super().wardrobe_item_location(character_id, slot_id, item_id, progress)
        service = Cold()
        window = self.window(service)
        original = window._wardrobe_state.slots["pants"]
        window.open_wardrobe_slot("pants")
        try:
            deadline = time.monotonic() + 2
            while not entered.is_set() and time.monotonic() < deadline:
                self.app.processEvents()
                QTest.qWait(5)
            self.assertTrue(entered.is_set())
            QTest.mouseClick(window.wardrobe_picker.cancel_button, Qt.MouseButton.LeftButton)
            self.wait(window)
            self.assertTrue(window.wardrobe_picker.isVisible())
            self.assertIn("已取消", window.wardrobe_picker.status_label.text())
            self.assertEqual(window._wardrobe_state.slots["pants"], original)
            self.assertIsNone(window._wardrobe_page_worker)
            service.slow = False
            gate.set()
            window.open_wardrobe_slot("pants")
            self.wait(window, lambda: window.wardrobe_picker._total_pages > 0)
            self.assertEqual(window._wardrobe_state.slots["pants"].item_id, original.item_id)
        finally:
            gate.set()


if __name__ == "__main__":
    unittest.main()
