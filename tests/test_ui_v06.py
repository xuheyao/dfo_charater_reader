"""v0.6 character framing, in-preview controls and sourced skill learning."""
from copy import deepcopy
from dataclasses import replace
import unittest

from PIL import Image

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_ui import pixels
import test_ui_v05 as v05
from dfo_reader.contracts import Action, Character, Clip, Frame, Job, Layer, RenderTransform, ThumbnailCell


class LearningService(v05.PreviewService):
    def skill_actions(self, character_id, job_id, progress=None, *, verify=True):
        return (Action("skill", "來源技能", "公開技能", playback_status="playable_recording", source_count=1),
                Action("unknown", "待核技能", "公開技能", False, playback_status="metadata_only"))

    def skill_tree(self, character_id, job_id, progress=None, *, verify=True):
        return {"nodes": ({"id": "skill", "label": "來源技能", "required_level": 20,
                            "group_id": "branch", "icon_ref": "fixture::skill.img#4", "available": True,
                            "playback_status": "playable_recording", "source_row": None, "source_column": None,
                            "source_paths": ("fixture-skill-learning-source",)},
                           {"id": "unknown", "label": "待核技能", "required_level": None, "icon_ref": None,
                            "group_id": "branch", "playback_status": "metadata_only"}),
                "groups": ({"id": "branch", "label": "來源職業"},), "native_layout_verified": False,
                "layout_source": "fixture metadata", "notes": ("只有等級有來源；未取得原版K位置。",)}

    def skill_icon(self, character_id, action_id, progress=None):
        return ThumbnailCell(action_id, action_id, pixels("#8844bb", (28, 28)),
                             source_paths=("fixture::skill.img#4",), icon_kind="skill_icon")


class StudioV06Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v05.StudioV05Tests.setUp
    tearDown = v05.StudioV05Tests.tearDown
    wait = v05.StudioV05Tests.wait
    window = v05.StudioV05Tests.window

    def test_character_center_ignores_fx_scene_and_stays_fixed_across_source_motion(self):
        window = self.window()
        frames = tuple(Frame(delay, index, (
            Layer("body", pixels("#2488bb", (32, 64)), 300 + index * 80, 350 + index * 20),
            Layer("effect", pixels("#eeaa22", (800, 600)), -200, -100, "effects"),
            Layer("room", pixels("#334455", (1280, 720)), 0, 0, "scene")), index)
            for index, delay in enumerate((80, 160)))
        original = deepcopy([(frame.duration_ms, frame.source_index, [(layer.x, layer.y) for layer in frame.layers]) for frame in frames])
        window.set_clip(Clip("角色固定觀看", frames, source_viewport=(0, 0, 1280, 720)))
        self.assertEqual(window.preview.character_bounds, QRectF(300, 350, 112, 84))
        self.assertEqual(window.preview.camera_center, QPointF(356, 392))
        origin = window.preview.scene_origin()
        scale = window.preview.camera_scale
        window.select_frame(1)
        self.assertEqual(window.preview.scene_origin(), origin)
        window.effects_check.setChecked(False)
        window.scene_check.setChecked(True)
        self.assertEqual(window.preview.camera_center, QPointF(356, 392))
        self.assertEqual(window.preview.camera_scale, scale)
        window._set_preview_zoom(2)
        self.assertEqual(window.preview.camera_center, QPointF(396, 402))
        zoomed_origin = window.preview.scene_origin()
        window.select_frame(0)
        self.assertEqual(window.preview.scene_origin(), zoomed_origin)
        self.assertEqual([(frame.duration_ms, frame.source_index, [(layer.x, layer.y) for layer in frame.layers]) for frame in frames], original)

    def test_manual_pan_and_zoom_remain_relative_to_character_across_coordinate_spaces(self):
        window = self.window()
        window.set_clip(Clip("基本動作來源", (Frame(80, 0, (Layer("body", pixels("#3344bb", (16, 32)), -8, -32),)),)))
        window._set_preview_zoom(2)
        QTest.mousePress(window.preview, Qt.MouseButton.RightButton, pos=QPoint(200, 120))
        move = QMouseEvent(QEvent.Type.MouseMove, QPointF(242, 102), QPointF(242, 102),
                          Qt.MouseButton.NoButton, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(window.preview, move)
        QTest.mouseRelease(window.preview, Qt.MouseButton.RightButton, pos=QPoint(242, 102))
        offset = window.preview.camera_center - window.preview.character_bounds.center()
        window._clear_clip()
        target = Clip("不同座標技能", (Frame(None, 0, (Layer("body", pixels("#3344bb", (16, 32)), 500, 300),)),),
                      source_viewport=(0, 0, 1280, 720), sequence_source="client_replay", timing_source="replay_preview")
        window.set_clip(target)
        self.assertEqual(window.preview.camera_scale, 2)
        self.assertEqual(window.preview.camera_center - window.preview.character_bounds.center(), offset)
        center = window.preview.camera_center
        window.set_clip(target)
        self.assertEqual(window.preview.camera_center, center)
        self.assertEqual((target.frames[0].layers[0].x, target.frames[0].layers[0].y), (500, 300))

    def test_character_camera_uses_visible_alpha_inside_padded_source_canvas(self):
        window = self.window()
        image = Image.new("RGBA", (320, 240))
        image.paste((204, 34, 85, 255), (10, 180, 42, 236))
        transform = RenderTransform(-1.25, .75, -160, -120)
        body = Layer("padded body", image, 300, 350, "body", "fixture original padded crop", transform, image.size)
        transparent = Layer("empty clothing", Image.new("RGBA", (800, 600)), 0, 0, "clothes")
        clip = Clip("透明來源邊界", (Frame(None, 7, (body, transparent)),), source_viewport=(0, 0, 1280, 720))
        original = image.tobytes(), body.x, body.y, body.render_transform, body.image_size
        window.set_clip(clip)
        self.assertEqual(window.preview.scene_bounds, QRectF(0, 0, 1280, 720))
        self.assertEqual(window.preview.character_bounds, QRectF(447.5, 395, 40, 42))
        self.assertEqual(window.preview.camera_center, QPointF(467.5, 416))
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        window._set_preview_zoom(2)
        rendered = window.preview.grab().toImage()
        points = [(x, y) for y in range(rendered.height()) for x in range(rendered.width())
                  if rendered.pixelColor(x, y).name() == "#cc2255"]
        self.assertTrue(points)
        self.assertAlmostEqual((min(x for x, y in points) + max(x for x, y in points) + 1) / 2,
                               rendered.width() / 2, delta=1)
        self.assertAlmostEqual((min(y for x, y in points) + max(y for x, y in points) + 1) / 2,
                               rendered.height() / 2, delta=1)
        self.assertEqual((image.tobytes(), body.x, body.y, body.render_transform, body.image_size), original)

    def test_preview_controls_overlay_no_search_or_skill_tab_and_body_row_has_no_space(self):
        window = self.window()
        self.assertEqual([window.resource_tabs.tabText(index) for index in range(window.resource_tabs.count())],
                         ["基礎動作", "切片索引", "我的動作"])
        self.assertFalse(hasattr(window, "action_search"))
        self.assertFalse(window.pose_browser.table_combo.isVisible())
        self.assertEqual(window.pose_browser.layout().indexOf(window.pose_browser.table_combo), -1)
        self.assertTrue(window.preview_controls.isAncestorOf(window.skill_button))
        self.assertTrue(window.preview_controls.isAncestorOf(window.wardrobe_toggle))
        self.assertTrue(window.preview_controls.isAncestorOf(window.view_button))
        for width, height, preview_height in ((1440, 900, 520), (1366, 768, 388)):
            window.resize(width, height)
            self.app.processEvents()
            self.assertEqual((window.width(), window.height()), (width, height))
            self.assertGreaterEqual(window.preview.height(), preview_height)
            self.assertTrue(window.preview_controls.parentWidget().rect().contains(window.preview_controls.geometry()))

    def test_skill_learning_uses_source_icon_and_level_groups_and_icon_loads_current_source(self):
        window = self.window(LearningService())
        window.show_skill_learning()
        self.wait(lambda: not window._workers)
        panel = window.skill_learning
        self.assertFalse(panel.tiles["skill"].icon().isNull())
        self.assertNotIn("unknown", panel.tiles)
        self.assertIn("原版 K", panel.source_note.text())
        self.assertFalse(panel.content.edges)
        QTest.mouseClick(panel.tiles["skill"], Qt.MouseButton.LeftButton)
        self.wait(lambda: window._loaded_action_id == "skill" and not window._workers)
        self.assertIsNone(window._local_action)
        self.assertFalse(window.apply_segment_button.isEnabled())
        self.assertIn("唯讀", window.edit_mode_label.text())

    def test_unverified_icon_and_k_positions_are_not_replaced_by_a_generic_official_claim(self):
        window = self.window(LearningService())
        window.show_metadata_check.setChecked(True)
        window.show_skill_learning()
        self.wait(lambda: not window._workers)
        tile = window.skill_learning.tiles["unknown"]
        self.assertTrue(tile.icon().isNull())
        self.assertIn("圖示未取得", tile.text())
        self.assertIn("未核實", window.skill_learning.source_note.text())

    def test_recording_wardrobe_uses_backend_capability_and_retains_unsupported_diagnostics(self):
        window = self.window()
        clip = Clip("可核換裝錄製", (Frame(None, 0, (Layer("body", pixels("#3344bb")),), 0),),
                    sequence_source="client_replay", timing_source="replay_preview")
        clip.can_override_outfit = True
        clip.outfit_supported_slots = ("skin", "hair", "pants")
        clip.outfit_diagnostics = ("fixture verified actor; weapon preserved",)
        window.set_clip(clip)
        self.assertTrue(window.wardrobe_panel.isEnabled())
        self.assertTrue(window.wardrobe_panel.slot_buttons["pants"].isEnabled())
        self.assertFalse(window.wardrobe_panel.slot_buttons["coat"].isEnabled())
        clip.can_override_outfit = False
        clip.outfit_diagnostics = ("fixture actor mapping unsupported",)
        window.set_clip(clip)
        self.assertFalse(window.wardrobe_panel.isEnabled())
        self.assertIn("fixture actor mapping unsupported", window.wardrobe_panel.toolTip())

    def test_verified_changed_basic_action_is_orange_and_raw_pose_indices_stay_original(self):
        class Changed(v05.PreviewService):
            def basic_actions(self, character_id, job_id=""):
                return (Action("changed-attack", "攻擊", "來源動作", basic_changed=True,
                               change_evidence=("fixture verified job attack source",)),)
        window = self.window(Changed())
        item = window.basic_action_list.item(0)
        self.assertEqual(item.background().color().name(), "#fff0c7")
        self.assertIn("變更", item.text())
        self.assertIn("fixture verified job attack source", item.toolTip())
        self.assertIsNotNone(window.basic_action_list.itemWidget(item))
        self.assertEqual([tile.property("image_index") for tile in window.pose_browser.tiles], list(range(window.pose_browser.PAGE_SIZE)))

    def test_transformation_job_starts_at_declared_source_sample_and_has_no_normal_body_demos(self):
        class Transformed(v05.LazyService):
            def ensure_character(self, character_id, progress=None):
                character = Character(character_id, character_id, (
                    Job(character_id + ":base", "基礎職業"),
                    Job(character_id + ":transformed", "戰鬥法師 - 第一覺醒", (Action("transform", "來源變身"),),
                        variant_kind="transformation", preview_action_id="transform", basic_demos_allowed=False)))
                self.ready[character_id] = character
                return character

            def load_clip(self, character_id, job_id, action_id, progress=None, *, outfit=None):
                if action_id != "transform":
                    return super().load_clip(character_id, job_id, action_id, progress, outfit=outfit)
                result = Clip("來源變身", tuple(Frame(None, index,
                    (Layer("body", pixels("#cc2255" if index >= 2 else "#2255cc"), 300, 300),),
                    index, preview_duration_ms=80) for index in range(4)), timing_source="replay_preview",
                    sequence_source="client_replay", source_viewport=(0, 0, 800, 600))
                result.initial_sample_index = 2
                return result
        window = self.window(Transformed(), scan=True)
        self.wait(lambda: window._clip is not None and not window._workers)
        window.job_combo.setCurrentIndex(1)
        self.wait(lambda: window._clip is not None and window._clip.label == "來源變身" and not window._workers)
        self.assertEqual(window.basic_action_list.count(), 0)
        self.assertEqual(window.current_frame_index, 2)
        self.assertEqual([frame.source_index for frame in window._frames], [0, 1, 2, 3])
        self.assertTrue(all(frame.duration_ms is None for frame in window._frames))
        self.assertEqual(window._frames[2].layers[0].image.getpixel((0, 0))[:3], (204, 34, 85))

    def test_recorded_outfit_reuses_clip_without_reload_and_keeps_current_sample_view_and_time(self):
        class Reuse(v05.PreviewService):
            applied = 0
            def apply_recording_outfit(self, character_id, clip, outfit, progress=None):
                self.applied += 1
                frames = tuple(replace(frame, layers=(
                    replace(frame.layers[0], image=pixels("#2244bb", (16, 32))), *frame.layers[1:])) for frame in clip.frames)
                return replace(clip, frames=frames)
        service = Reuse()
        window = self.window(service)
        effect = Layer("FX", pixels("#bb8822"), 310, 350, "effects")
        clip = Clip("覆蓋同一錄製", tuple(Frame(None, index, (
            Layer("body", pixels("#bb4422", (16, 32)), 300 + index, 340), effect), index,
            source_tick=index * 80, preview_duration_ms=80) for index in range(3)),
            timing_source="replay_preview", sequence_source="client_replay", source_viewport=(0, 0, 640, 480),
            can_override_outfit=True, outfit_supported_slots=("skin", "pants", "coat", "hair"))
        window.set_clip(clip)
        window.seek_time(120)
        window._set_preview_zoom(2)
        window.scene_check.setChecked(True)
        window.timeline_zoom.setValue(400)
        center, source_loads = window.preview.camera_center, len(service.loaded)
        before = [(frame.source_index, frame.source_tick, frame.duration_ms, frame.preview_duration_ms) for frame in clip.frames]
        window._choose_wardrobe_item("pants", "archer:pants:1")
        self.wait(lambda: not window._workers)
        self.assertEqual(service.applied, 1)
        self.assertEqual(len(service.loaded), source_loads)
        self.assertEqual(window.current_frame_index, 1)
        self.assertEqual(window.current_position_ms, 120)
        self.assertEqual(window.preview.camera_scale, 2)
        self.assertEqual(window.preview.camera_center, center)
        self.assertEqual(window.timeline_zoom.value(), 400)
        self.assertTrue(window.scene_check.isChecked())
        self.assertEqual([(frame.source_index, frame.source_tick, frame.duration_ms, frame.preview_duration_ms) for frame in window._frames], before)
        self.assertIs(window._frames[1].layers[1], effect)
        self.assertEqual(window._frames[1].layers[0].image.getpixel((0, 0))[:3], (34, 68, 187))


if __name__ == "__main__":
    unittest.main()
