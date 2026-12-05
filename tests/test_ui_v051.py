"""Reader follow-up: skill visibility/composition, raw selection and linked skin."""
from copy import deepcopy
import hashlib
from pathlib import Path
import unittest

from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractSpinBox, QApplication

from test_ui import pixels
import test_ui_v05 as v05
from dfo_reader import action_projects as projects
from dfo_reader.contracts import Action, Clip, Frame, Layer, PoseTable, ThumbnailCell, ThumbnailPage


class SkillService(v05.PreviewService):
    def load_clip(self, character_id, job_id, action_id, progress=None, *, outfit=None):
        if str(action_id).startswith("base:"):
            return super().load_clip(character_id, job_id, action_id, progress, outfit=outfit)
        return Clip("測試錄製技能", tuple(Frame(None, index, (
            Layer("body", pixels("#4186bc", (16, 32)), 300 + index, 348),
            Layer("effect", pixels("#edb722", (32, 32)), 334, 342, "effects")),
            image_index=index, source_tick=index * 80, preview_duration_ms=80) for index in range(2)),
            timing_source="replay_preview", sequence_source="client_replay", source_viewport=(0, 0, 640, 480))


class SkinService(v05.PreviewService):
    def effective_pose_table(self, character_id, outfit=None, progress=None):
        item = (outfit or {}).get("skin", {}).get("item_id")
        alternate = str(item).endswith(":1")
        return PoseTable(f"{character_id}.npk::{'other' if alternate else 'body'}.img",
                         "other.img" if alternate else "body.img", 3 if alternate else 37,
                         source_paths=("actual-skin.img",))

    def load_pose(self, character_id, body_sheet_id, image_index, progress=None, *, outfit=None,
                  apply_outfit=True, keep_hair=False):
        table = self.effective_pose_table(character_id, outfit)
        if not 0 <= image_index < table.frame_count:
            raise ValueError("此皮膚沒有該來源索引")
        return super().load_pose(character_id, table.id, image_index, progress, outfit=outfit,
                                 apply_outfit=apply_outfit, keep_hair=keep_hair)

    def pose_page(self, character_id, body_sheet_id, page=0, page_size=16, progress=None, *,
                  outfit=None, apply_outfit=True, keep_hair=False):
        table = self.effective_pose_table(character_id, outfit)
        cells = tuple(ThumbnailCell(str(index), str(index), pixels("#507090"), image_index=index)
                      for index in range(page * page_size, min(table.frame_count, (page + 1) * page_size)))
        return ThumbnailPage(cells, page, page_size, table.frame_count, 0, (table.frame_count + page_size - 1) // page_size)


class StudioV051Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v05.StudioV05Tests.setUp
    tearDown = v05.StudioV05Tests.tearDown
    wait = v05.StudioV05Tests.wait
    window = v05.StudioV05Tests.window

    def skill(self, window, action_id="skill"):
        window._request_clip(action_id, "測試錄製技能")
        self.wait(lambda: window._clip is not None and window._clip.sequence_source == "client_replay" and not window._workers)

    def test_replay_effects_default_visible_and_user_choice_survives_raw_and_skill_changes(self):
        window = self.window(SkillService())
        window._gallery_pose_selected(window.pose_browser.table_id, 0)
        self.wait(lambda: not window._workers)
        self.skill(window)
        self.assertTrue(window.effects_check.isChecked())
        self.assertTrue(window.effects_check.isEnabled())
        self.assertTrue(any(layer.kind == "effects" for layer in window.preview._prepared_frame))
        window.effects_check.setChecked(False)
        self.skill(window, "skill-again")
        self.assertFalse(window.effects_check.isChecked())
        window._gallery_pose_selected(window.pose_browser.table_id, 1)
        self.wait(lambda: not window._workers)
        self.assertTrue(window.effects_check.isChecked())
        self.skill(window, "skill-after-raw")
        self.assertFalse(window.effects_check.isChecked())
        window.effects_check.setChecked(True)
        self.skill(window, "skill-next")
        self.assertTrue(window.effects_check.isChecked())

    def test_auto_browse_camera_is_released_for_a_different_skill_coordinate_space(self):
        window = self.window(SkillService())
        window._gallery_pose_selected(window.pose_browser.table_id, 0)
        self.wait(lambda: not window._workers)
        window.pose_browser.autoplay_button.setChecked(True)
        self.wait(lambda: window._frames and window._frames[0].image_index == 1)
        window.pose_browser.stop_autoplay()
        self.wait(lambda: not window._workers)
        self.assertIsNotNone(window._pose_frozen_table_id)
        self.skill(window)
        self.assertIsNone(window._pose_frozen_table_id)
        self.assertFalse(window.preview.has_manual_view)
        # The independent pose column narrows the preview. Make room for the
        # off-character FX sample without changing the automatic camera.
        window.wardrobe_toggle.setChecked(False)
        window.effect_blend_combo.setCurrentIndex(window.effect_blend_combo.findData("rgba"))
        self.app.processEvents()
        self.assertFalse(window.preview.has_manual_view)
        point = window.preview.scene_origin() + window.preview.camera_scale * QPoint(342, 350)
        snapshot = window.preview.grab().toImage()
        self.assertTrue(snapshot.rect().contains(point.toPoint()))
        self.assertEqual(snapshot.pixelColor(point.toPoint()).name(), "#edb722")

    def test_screen_blend_removes_only_effect_black_backing_and_preserves_source_pixels(self):
        window = self.window()
        fx = Image.new("RGBA", (12, 12), "black")
        for x in range(5, 8):
            for y in range(5, 8):
                fx.putpixel((x, y), (255, 96, 0, 255))
        original = hashlib.sha256(fx.tobytes()).hexdigest()
        clip = Clip("有黑底的發光貼圖", (Frame(None, 0, (
            Layer("black body", pixels("#000000", (4, 4)), -8, -8),
            Layer("black coat", pixels("#000000", (3, 3)), -4, -8, "clothes"),
            Layer("glow", fx, 0, 0, "effects")),),), timing_source="preview_only")
        window.set_clip(clip)
        window.preview.set_zoom(4)
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        window.dark_background_check.setChecked(True)
        self.app.processEvents()
        origin = window.preview.scene_origin()
        def color(x, y):
            point = origin + QPoint(x * 4 + 1, y * 4 + 1)
            return window.preview.grab().toImage().pixelColor(point.toPoint()).name()
        self.assertEqual(color(1, 1), "#263445")
        self.assertEqual(color(-7, -7), "#000000")
        self.assertEqual(color(-3, -7), "#000000")
        self.assertNotEqual(color(6, 6), "#263445")
        window.effect_blend_combo.setCurrentIndex(window.effect_blend_combo.findData("rgba"))
        self.app.processEvents()
        self.assertEqual(color(1, 1), "#000000")
        self.assertEqual(color(6, 6), "#ff6000")
        self.assertEqual(hashlib.sha256(fx.tobytes()).hexdigest(), original)
        self.assertEqual([(layer.x, layer.y) for layer in clip.frames[0].layers], [(-8, -8), (-4, -8), (0, 0)])

    def test_metadata_rows_hidden_by_default_have_icons_and_source_control_restores_them(self):
        window = self.window()
        actions = (Action("meta", "只有資料", "公開技能", False, playback_status="metadata_only"),
                   Action("recording", "技能錄製", "公開技能", playback_status="playable_recording", source_count=1),
                   Action("unsupported", "未支援錄製", "公開技能", False, playback_status="recording_unsupported", source_count=1))
        window._skill_catalog_loaded(window._skill_generation, actions)
        self.assertEqual(window.action_list.count(), 3)
        self.assertTrue(window.action_list.item(0).isHidden())
        self.assertFalse(window.action_list.item(1).isHidden())
        self.assertFalse(window.action_list.item(2).isHidden())
        self.assertTrue(all(not window.action_list.item(index).icon().isNull() for index in range(3)))
        window.show_metadata_check.setChecked(True)
        self.assertFalse(window.action_list.item(0).isHidden())
        self.assertEqual(window.action_list.item(0).data(Qt.ItemDataRole.UserRole), actions[0])

    def test_raw_ctrl_shift_selection_across_pages_copies_actual_indices_and_pastes_after_local_selection(self):
        window = self.window()
        window.create_local_action()
        self.wait(lambda: not window._workers)
        window.insert_selected_slice()
        self.wait(lambda: not window._workers)
        original_segment = window._local_action.segments[0]
        window.timeline.set_selection((0,))
        window.segment_duration.setValue(250)
        window.resource_tabs.setCurrentIndex(0)
        gallery = window.pose_browser
        QTest.mouseClick(gallery.tiles[2], Qt.MouseButton.LeftButton)
        self.wait(lambda: not window._workers)
        QTest.mouseClick(gallery.tiles[5], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        self.wait(lambda: not window._workers)
        QTest.mouseClick(gallery.tiles[9], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
        self.wait(lambda: not window._workers)
        self.assertEqual(gallery.selected_indices, (5, 6, 7, 8, 9))
        gallery.request_page(1)
        self.wait(lambda: not window._workers)
        QTest.mouseClick(gallery.tiles[2], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        self.wait(lambda: not window._workers)
        last_index = gallery.PAGE_SIZE + 2
        self.assertEqual(gallery.selected_indices, (5, 6, 7, 8, 9, last_index))
        QTest.keyClick(gallery.tiles[2], Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        clipboard = projects.clipboard_from_json(QApplication.clipboard().text())
        self.assertEqual([segment.image_index for segment in clipboard.segments], [5, 6, 7, 8, 9, last_index])
        self.assertTrue(all(segment.source_duration_ms is None and segment.duration_origin == "user"
                            and segment.duration_ms == 250 for segment in clipboard.segments))
        QTest.keyClick(gallery.tiles[2], Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.wait(lambda: window._local_action is not None and not window._workers)
        self.assertEqual(window._local_action.segments[0], original_segment)
        self.assertEqual([segment.image_index for segment in window._local_action.segments[1:]], [5, 6, 7, 8, 9, last_index])
        self.assertTrue(all(segment.body_sheet_id == gallery.table_id for segment in clipboard.segments))

    def test_integer_enter_jump_has_no_prefix_arrows_or_jump_button(self):
        window = self.window()
        gallery = window.pose_browser
        self.assertEqual(gallery.index_jump.prefix(), "")
        self.assertEqual(gallery.index_jump.buttonSymbols(), QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.assertFalse(hasattr(gallery, "jump_button"))
        gallery.index_jump.lineEdit().selectAll()
        QTest.keyClicks(gallery.index_jump.lineEdit(), "36")
        QTest.keyClick(gallery.index_jump.lineEdit(), Qt.Key.Key_Return)
        self.wait(lambda: window._frames and window._frames[0].image_index == 36 and not window._workers)
        self.assertEqual(gallery.page, 36 // gallery.PAGE_SIZE)
        self.assertEqual(gallery.selected_indices, (36,))
        self.assertEqual(window._frames[0].layers, ())

    def test_raw_table_follows_template_skin_and_out_of_range_index_is_not_clamped(self):
        window = self.window(SkinService())
        gallery = window.pose_browser
        self.assertFalse(gallery.table_combo.isEnabled())
        self.assertFalse(window.pose_table_combo.isEnabled())
        window._gallery_pose_selected(gallery.table_id, 7)
        self.wait(lambda: not window._workers)
        window._choose_wardrobe_item("skin", "archer:skin:1")
        self.wait(lambda: not window._workers)
        self.assertEqual(gallery.table_id, "archer.npk::body.img")
        self.assertEqual(window._frames[0].image_index, 7)
        self.assertTrue(window._save_pose_outfit_template("current", label="獨立皮膚"))
        self.wait(lambda: not window._workers)
        self.assertEqual(gallery.table_id, "archer.npk::other.img")
        self.assertEqual(window.slice_index.value(), 7)
        self.assertEqual(gallery.index_jump.value(), 7)
        self.assertEqual(window._frames, ())
        self.assertIn("沒有索引 7", window.edit_status.text())
        QTest.keyClick(gallery.index_jump, Qt.Key.Key_Return)
        self.wait(lambda: not window._workers)
        self.assertEqual(window.slice_index.value(), 7)
        self.assertEqual(window._frames, ())
        gallery.index_jump.setValue(2)
        QTest.keyClick(gallery.index_jump, Qt.Key.Key_Return)
        self.wait(lambda: window._frames and window._frames[0].image_index == 2 and not window._workers)
        self.assertEqual(window._clip.body_sheet_id, gallery.table_id)
        window.copy_selected_segments()
        clipboard = projects.clipboard_from_json(QApplication.clipboard().text())
        self.assertEqual(clipboard.segments[0].body_sheet_id, "archer.npk::other.img")
        self.assertEqual(clipboard.segments[0].source_image_index, 2)


if __name__ == "__main__":
    unittest.main()
