"""Real Qt interaction tests; fixtures are deliberately local and do not read game data."""

from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from io import BytesIO
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidgetItem

from dfo_reader.contracts import (Action, CatalogSnapshot, Character, Choice, Clip, Frame, Job, Layer,
                                  PoseTable, RenderTransform, Wardrobe, WardrobeItem, WardrobeSlot)
from dfo_reader import action_projects as projects
from dfo_reader.ui import MainWindow
from dfo_reader import preview as preview_module


def pixels(color: str, size: tuple[int, int] = (8, 8)) -> Image.Image:
    return Image.new("RGBA", size, color)


def native_clip(label: str = "來源動畫") -> Clip:
    return Clip(label, (
        Frame(80, 6, (Layer("body", pixels("#1234d0"), -4, -8),
                      Layer("clothes", pixels("#d03020", (4, 4)), -2, -4, "clothes"))),
        Frame(240, 7, (Layer("body", pixels("#1234d0", (4, 10)), -3, -10),)),
        Frame(40, 9, (Layer("body", pixels("#1234d0", (12, 4)), -6, -4),)),
    ), source_paths=("fixture.img",))


def catalog(*actions: Action) -> CatalogSnapshot:
    return CatalogSnapshot("local fixture", (Character("fighter", "格鬥家", (
        Job("job", "測試職業", actions or (Action("archive", "測試資源"),)),
    )),))


class StudioService:
    """Readable source fixtures and visible outfit pixels, with separate local rendering."""

    def __init__(self) -> None:
        self.loaded: list[tuple[str, str, object]] = []
        self.sources: dict[str, Clip] = {}

    def wardrobe(self, character_id: str) -> Wardrobe:
        slots = [WardrobeSlot("skin", "身體", (WardrobeItem(f"{character_id}:skin:0", "body.img", "fixture.npk", ("body.img",)),))]
        for slot, label in (("pants", "下裝"), ("coat", "上衣"), ("hair", "頭髮")):
            items = tuple(WardrobeItem(f"{character_id}:{slot}:{index}", f"{label} {index + 1}", "fixture.npk",
                                      (f"{slot}{index}.img",), (f"fixture.npk::{slot}{index}.img",), 8)
                          for index in range(2))
            slots.append(WardrobeSlot(slot, label, items, items[0].id))
        return Wardrobe(character_id, tuple(slots), {slot.id: {"enabled": True, "item_id": slot.default_item_id}
                                                     for slot in slots})

    def pose_library(self, character_id: str) -> tuple[PoseTable, ...]:
        return (PoseTable(f"{character_id}.npk::body.img", "真實來源測試 body.img", 8,
                          source_paths=(f"{character_id}.npk::body.img",)),)

    def basic_actions(self, character_id: str, job_id: str = "") -> tuple[Action, ...]:
        return tuple(Action(f"base:{name}", label, "基礎動作演示") for name, label in
                     (("idle", "站立 idle"), ("walk", "步行 walk"), ("run", "奔跑 run"), ("down", "倒地 down")))

    def _layers(self, character_id: str, index: int, outfit: object = None) -> tuple[Layer, ...]:
        states = outfit if outfit is not None else self.wardrobe(character_id).default_outfit
        layers = ([Layer("body", pixels(f"#{60 + index * 8:02x}7390", (16, 32)), -8, -32)]
                  if states.get("skin", {}).get("enabled", True) else [])
        for slot, position, size, colors in (("pants", (-4, -12), (8, 8), ("#b84040", "#2868bf")),
                                              ("coat", (-4, -24), (8, 10), ("#3c9868", "#bd9540")),
                                              ("hair", (-3, -32), (6, 4), ("#b4a34a", "#603a8c"))):
            state = states.get(slot, {})
            if state.get("enabled"):
                alternative = int(str(state.get("item_id", "0")).rsplit(":", 1)[-1])
                layers.append(Layer(slot, pixels(colors[alternative], size), *position, "clothes",
                                    source=f"{character_id}.npk::{slot}{alternative}.img#IMG{index}"))
        return tuple(layers)

    def load_clip(self, character_id: str, job_id: str, action_id: str, progress=None, *, outfit=None) -> Clip:
        sheet = self.pose_library(character_id)[0].id
        self.loaded.append((character_id, action_id, outfit))
        clip = Clip(action_id, tuple(Frame(delay, index, self._layers(character_id, index, outfit), index,
                                          body_sheet_id=sheet) for index, delay in enumerate((80, 160, 240))),
                    body_sheet_id=sheet)
        self.sources.setdefault(character_id, clip)
        return clip

    def load_pose(self, character_id: str, body_sheet_id: str, image_index: int, progress=None, *, outfit=None) -> Clip:
        return Clip(f"IMG #{image_index}", (Frame(None, image_index, self._layers(character_id, image_index, outfit),
                    image_index, body_sheet_id=body_sheet_id),), timing_source="preview_only",
                    sequence_source="image_slice", body_sheet_id=body_sheet_id)

    def build_custom_clip(self, character_id: str, definition: dict, outfit=None) -> Clip:
        frames = tuple(Frame(frame["duration_ms"], index,
                             () if frame["image_index"] is None else self._layers(character_id, frame["image_index"], outfit),
                             frame["image_index"], body_sheet_id=frame.get("body_sheet_id", definition["body_sheet_id"]))
                       for index, frame in enumerate(definition["frames"]))
        return Clip(definition["label"], frames, sum(frame.duration_ms for frame in frames),
                    timing_source="authored", sequence_source="local_action", body_sheet_id=definition["body_sheet_id"])


def studio_catalog() -> CatalogSnapshot:
    return CatalogSnapshot("fixture", tuple(Character(character, label, (Job(f"{character}:job", "測試職業", (
        Action("body-sheet", "全部身體圖片表", "圖片表"), Action("skill", "系統技能"),
    )),)) for character, label in (("archer", "弓箭手"), ("fighter", "格鬥家"))))


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.windows: list[MainWindow] = []

    def tearDown(self) -> None:
        for window in self.windows:
            window.close()
        self.app.processEvents()
        self.temp.cleanup()

    def window(self, service: object | None = None) -> MainWindow:
        settings = QSettings(str(Path(self.temp.name) / f"settings-{len(self.windows)}.ini"), QSettings.Format.IniFormat)
        window = MainWindow(service or object(), root="local fixture", auto_scan=False, settings=settings)
        self.windows.append(window)
        window.show()
        window.activateWindow()
        self.app.processEvents()
        return window

    def wait_until(self, predicate, timeout: float = 3.) -> None:
        until = time.monotonic() + timeout
        while not predicate() and time.monotonic() < until:
            self.app.processEvents()
            QTest.qWait(5)
        self.assertTrue(predicate(), "Qt did not reach the expected state")

    def test_native_durations_seek_speed_loop_and_finish(self) -> None:
        window = self.window()
        clip = native_clip()
        clip.frames[1].image_index = 25
        clip.frames[1].preview_duration_ms = 999
        window.set_clip(clip)
        window.select_frame(1)
        self.assertEqual(window.current_position_ms, 80)
        self.assertIn("來源幀 #7", window.frame_readout.text())
        self.assertIn("IMG #25", window.frame_readout.text())
        self.assertIn("240 ms", window.frame_readout.text())
        window.select_frame(0)
        with patch("dfo_reader.ui.time.monotonic", return_value=1.0) as clock:
            window.play()
            clock.return_value = 1.1
            window._tick()
            self.assertEqual(window.current_frame_index, 1)
            self.assertAlmostEqual(window.current_position_ms, 100)
            window.speed_combo.setCurrentIndex(4)  # 2x preview, unchanged source durations.
            clock.return_value = 1.15
            window._tick()
            self.assertAlmostEqual(window.current_position_ms, 200)
            self.assertEqual([frame.duration_ms for frame in clip.frames], [80, 240, 40])
            window.loop_check.setChecked(False)
            clock.return_value = 2.
            window._tick()
            self.assertFalse(window.is_playing)
            self.assertFalse(window._timer.isActive())
            self.assertEqual(window.current_frame_index, 2)
            self.assertEqual(window.current_position_ms, 360)
            window.loop_check.setChecked(True)
            window.speed_combo.setCurrentIndex(2)
            clock.return_value = 3.
            window.play()
            clock.return_value = 3.37
            window._tick()
            self.assertAlmostEqual(window.current_position_ms, 10)
            self.assertEqual(window.current_frame_index, 0)
            window.pause()

    def test_replay_uses_tick_preview_delays_without_claiming_source_milliseconds(self) -> None:
        window = self.window()
        image = pixels("#335577")
        clip = Clip("實際錄製欄位的本機測試", (
            Frame(None, 0, (Layer("body", image),), 6, source_tick=22, preview_duration_ms=11),
            Frame(None, 1, (Layer("body", image),), 9, source_tick=33, preview_duration_ms=10),
            Frame(None, 2, (Layer("body", image),), 9, source_tick=43, preview_duration_ms=0),
        ), timing_source="replay_preview", sequence_source="client_replay", preview_frame_ms=100)
        window.set_clip(clip)
        self.assertEqual(window._total_ms, 21)
        self.assertEqual(window.mode_summary.text(), "技能回放預覽 · 時間刻度待核實")
        self.assertIn("1 tick = 1 ms", window.resource_detail.toPlainText())
        self.assertIn("非原生毫秒", window.resource_detail.toPlainText())
        with patch("dfo_reader.ui.time.monotonic", return_value=1.) as clock:
            window.play()
            clock.return_value = 1.012
            window._tick()
            self.assertEqual(window.current_frame_index, 1)
            self.assertIn("原始 tick：33", window.frame_readout.toolTip())
            self.assertIn("原始 tick 33", window.current_frame_info.text())
            window.loop_check.setChecked(False)
            clock.return_value = 2.
            window._tick()
            self.assertFalse(window.is_playing)
            self.assertEqual(window.current_position_ms, 21)
        window.select_frame(2)
        self.assertEqual(window.current_frame_index, 2)
        self.assertIn("預覽 0 ms*", window.frame_readout.text())
        self.assertTrue(window.time_label.text().endswith("ms*"))
        self.assertEqual([frame.duration_ms for frame in clip.frames], [None, None, None])
        self.assertIsNone(clip.duration_ms)

    def test_timeline_time_scale_is_proportional_and_key_click_preserves_source_index(self) -> None:
        window = self.window()
        window.set_clip(native_clip())
        boundaries = window.timeline.frame_boundaries
        self.assertAlmostEqual((boundaries[2] - boundaries[1]) / (boundaries[1] - boundaries[0]), 3)
        QTest.mouseClick(window.timeline.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(round(window.timeline.x_at_time(80)), window.timeline.KEY_Y))
        self.assertEqual(window.current_frame_index, 1)
        self.assertEqual(window.timeline.frame_index, 1)
        self.assertEqual(window.preview.frame_index, 1)
        self.assertEqual(window.current_position_ms, 80)
        self.assertFalse(window.is_playing)

    def test_time_scale_has_no_minimum_short_span_or_maximum_long_span_width(self) -> None:
        window = self.window()
        clip = Clip("來源時間比例", tuple(Frame(delay, index) for index, delay in enumerate((10, 20, 9970))))
        window.set_clip(clip)
        self.app.processEvents()
        widths = [window.timeline.segment_rect(index).width() for index in range(3)]
        self.assertLess(widths[0], 10)
        self.assertAlmostEqual(widths[1] / widths[0], 2)
        window.timeline_zoom.setValue(3200)
        self.assertGreater(window.timeline.segment_rect(2).width(), 1600)
        self.assertAlmostEqual(window.timeline.segment_rect(1).width() / window.timeline.segment_rect(0).width(), 2)
        window.set_clip(native_clip())
        self.assertEqual(window.timeline_zoom.value(), 100)
        self.assertEqual(window.timeline.horizontalScrollBar().maximum(), 0)
        window.set_clip(Clip("非整刻度全段顯示", (Frame(6363, 0), Frame(2713, 1))))
        self.assertEqual(window.timeline.horizontalScrollBar().maximum(), 0)

    def test_pose_navigation_keeps_original_motion_and_allows_continuous_seek_and_zero_marker(self) -> None:
        window = self.window()
        blue, red = pixels("#2266aa", (4, 4)), pixels("#cc3322", (4, 4))
        frames = (
            Frame(None, 0, (Layer("body", blue, 0, 0),), source_tick=20, preview_duration_ms=10),
            Frame(None, 1, (Layer("body", blue, 9, 0),), source_tick=30, preview_duration_ms=20),
            Frame(None, 2, (), source_tick=50, preview_duration_ms=30),
            Frame(None, 3, (), source_tick=80, preview_duration_ms=20),
            Frame(None, 4, (Layer("body", red, 12, 0),), source_tick=100, preview_duration_ms=40),
            Frame(None, 5, (Layer("body", red, 12, 0),), source_tick=140, preview_duration_ms=0),
        )
        clip = Clip("原樣本持續運動", frames, timing_source="replay_preview", sequence_source="client_replay",
                    source_viewport=(0, 0, 24, 16))
        window.set_clip(clip)
        self.assertEqual(len(window.timeline.segments), 4)
        self.assertEqual(len(window._frames), 6)
        window.preview.set_zoom(4)
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        with patch("dfo_reader.ui.time.monotonic", return_value=1.) as clock:
            window.play()
            clock.return_value = 1.015
            window._tick()
            self.assertEqual(window.current_frame_index, 1)
            self.assertAlmostEqual(window.timeline.playhead_time_ms, 15)
            clock.return_value = 1.018
            window._tick()
            self.assertAlmostEqual(window.timeline.playhead_time_ms, 18)
            window.pause()
        self.app.processEvents()
        origin = window.preview.scene_origin()
        point = QPoint(round(origin.x() + 10 * 4 + 1), round(origin.y() + 1 * 4 + 1))
        self.assertEqual(window.preview.grab().toImage().pixelColor(point).name(), "#2266aa")
        window.select_frame(0)
        QTest.keyClick(window, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(window.current_frame_index, 1)
        QTest.keyClick(window, Qt.Key.Key_Right)
        self.assertEqual(window.current_frame_index, 2)
        self.assertEqual(window.timeline.selected_segment.kind, "no_body")
        self.assertEqual(window.preview._prepared_frame, ())
        QTest.mouseClick(window.next_button, Qt.MouseButton.LeftButton)
        self.assertEqual(window.current_frame_index, 4)
        QTest.keyClick(window, Qt.Key.Key_Right)
        self.assertEqual(window.current_frame_index, 5)
        self.assertEqual(window.current_position_ms, 120)
        self.assertEqual(window.timeline.selected_segment.duration_ms, 0)
        QTest.keyClick(window, Qt.Key.Key_Left)
        self.assertEqual(window.current_frame_index, 4)
        QTest.keyClick(window, Qt.Key.Key_Home)
        self.assertEqual(window.current_frame_index, 0)
        QTest.keyClick(window, Qt.Key.Key_End)
        self.assertEqual(window.current_frame_index, 5)
        QTest.mouseClick(window.timeline.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(round(window.timeline.x_at_time(15)), 12))
        self.assertEqual(window.current_frame_index, 1)
        self.assertAlmostEqual(window.current_position_ms, 15, delta=.2)
        self.assertEqual(window.timeline.selected_segment.sample_count, 2)
        QTest.mousePress(window.timeline.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(round(window.timeline.x_at_time(5)), 12))
        QTest.mouseMove(window.timeline.viewport(), QPoint(round(window.timeline.x_at_time(90)), 12))
        self.app.processEvents()
        self.assertAlmostEqual(window.current_position_ms, 90, delta=.2)
        QTest.mouseRelease(window.timeline.viewport(), Qt.MouseButton.LeftButton,
                           pos=QPoint(round(window.timeline.x_at_time(90)), 12))
        self.assertEqual(window.current_frame_index, 4)
        self.assertAlmostEqual(window.current_position_ms, 90, delta=.2)
        self.assertEqual(tuple(frame.preview_duration_ms for frame in frames), (10, 20, 30, 20, 40, 0))
        self.assertTrue(all(frame.duration_ms is None for frame in frames))

    def test_zero_duration_frames_remain_inspectable_without_busy_playback(self) -> None:
        window = self.window()
        clip = native_clip()
        clip.frames[0].duration_ms = 0
        clip.frames[1].duration_ms = 100
        clip.frames[2].duration_ms = 0
        window.set_clip(clip)
        self.assertEqual(window.current_frame_index, 0)
        window.select_frame(2)
        self.assertEqual(window.current_frame_index, 2)
        self.assertEqual(window.current_position_ms, 100)
        with patch("dfo_reader.ui.time.monotonic", return_value=1.) as clock:
            window.play()
            clock.return_value = 1.01
            window._tick()
            self.assertEqual(window.current_frame_index, 1)
            self.assertEqual([frame.duration_ms for frame in clip.frames], [0, 100, 0])
        window.pause()
        clip.frames[1].duration_ms = 0
        window.set_clip(clip)
        self.assertFalse(window.play_button.isEnabled())
        window.play()
        self.assertFalse(window._timer.isActive())
        window.select_frame(1)
        self.assertEqual(window.current_frame_index, 1)

    def test_script_source_is_saved_restored_and_clearable(self) -> None:
        class ScriptReader:
            def __init__(self):
                self.roots = []

            def set_scripts_root(self, root):
                self.roots.append(root)

            def scan(self, root, progress):
                return CatalogSnapshot(root, ())

        reader = ScriptReader()
        window = self.window(reader)
        self.assertEqual(reader.roots, [])
        window.set_scripts_folder("C:/resolved-animation-scripts")
        self.wait_until(lambda: window._snapshot is not None)
        self.assertEqual(reader.roots[-1], "C:/resolved-animation-scripts")
        restored = ScriptReader()
        second = MainWindow(restored, auto_scan=False, settings=window.settings)
        self.windows.append(second)
        second.scan()
        self.wait_until(lambda: second._snapshot is not None)
        self.assertEqual(restored.roots, ["C:/resolved-animation-scripts"])
        second.use_client_scripts()
        self.wait_until(lambda: second._snapshot is not None)
        self.assertIsNone(restored.roots[-1])
        self.assertEqual(second.settings.value("scriptsRoot"), "")

    def test_origin_is_stable_and_clothing_toggle_changes_actual_pixels(self) -> None:
        window = self.window()
        window.set_clip(native_clip())
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        window.preview.set_zoom(4)
        before_origin = window.preview.scene_origin()
        before_bounds = window.preview.scene_bounds
        window.select_frame(2)
        self.assertEqual(window.preview.scene_origin(), before_origin)
        self.assertEqual(window.preview.scene_bounds, before_bounds)
        window.select_frame(0)
        origin = window.preview.scene_origin()
        point = QPoint(round(origin.x() - 4 + 2), round(origin.y() - 12 + 2))
        self.app.processEvents()
        shown = window.preview.grab().toImage().pixelColor(point)
        self.assertEqual(shown.name(), "#d03020")
        window.clothes_check.setChecked(False)
        self.app.processEvents()
        hidden = window.preview.grab().toImage().pixelColor(point)
        self.assertEqual(hidden.name(), "#1234d0")
        self.assertTrue(window.clothes_check.isEnabled())
        self.assertFalse(window.effects_check.isEnabled())

    def test_source_viewport_excludes_offscreen_layers_without_changing_source_positions(self) -> None:
        window = self.window()
        window.effect_blend_combo.setCurrentIndex(window.effect_blend_combo.findData("rgba"))
        layers = (Layer("body", pixels("#1234d0"), 20, 20),
                  Layer("effect", pixels("#dd2200"), -4, 20, "effects"),
                  Layer("far scene", pixels("#00aa11"), 500, 20, "effects"))
        clip = Clip("來源共用外框", (Frame(80, 0, layers),), source_viewport=(0, 0, 40, 40))
        window.set_clip(clip)
        self.assertEqual(window.preview.scene_bounds.getRect(), (0., 0., 40., 40.))
        self.assertEqual([layer.x for layer in clip.frames[0].layers], [20, -4, 500])
        window.preview.set_zoom(2)
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        self.app.processEvents()
        origin = window.preview.scene_origin()
        image = window.preview.grab().toImage()
        outside = QPoint(round(origin.x() - 4 + 1), round(origin.y() + 46 + 1))
        inside = QPoint(round(origin.x() + 2 + 1), round(origin.y() + 46 + 1))
        self.assertEqual(image.pixelColor(outside).name(), "#f9fafc")
        self.assertEqual(image.pixelColor(inside).name(), "#dd2200")

    def test_replay_transform_applies_pivot_scale_tint_and_alpha_to_the_original_crop(self) -> None:
        window = self.window()
        source = Image.new("RGBA", (2, 2), (200, 100, 50, 255))
        transform = RenderTransform(scale_x=2, scale_y=3, offset_x=-1, offset_y=-2,
                                    rgba=(128, 255, 255, 128))
        clip = Clip("來源縮放與透明度", (Frame(80, 0, (
            Layer("body", source, 10, 20, render_transform=transform),)),), source_viewport=(0, 0, 40, 40))
        window.set_clip(clip)
        window.preview.set_zoom(4)
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        self.app.processEvents()
        origin = window.preview.scene_origin()
        image = window.preview.grab().toImage()
        inside = QPoint(round(origin.x() + 9 * 4 + 1), round(origin.y() + 16 * 4 + 1))
        outside = QPoint(round(origin.x() + 7 * 4 + 1), round(origin.y() + 16 * 4 + 1))
        color = image.pixelColor(inside)
        for actual, expected in zip((color.red(), color.green(), color.blue()), (174, 175, 151)):
            self.assertLessEqual(abs(actual - expected), 2)
        self.assertEqual(image.pixelColor(outside).name(), "#f9fafc")
        self.assertEqual(source.size, (2, 2))
        self.assertEqual((clip.frames[0].layers[0].x, clip.frames[0].layers[0].y), (10, 20))

    def test_compressed_frames_decode_on_demand_and_remain_correct_after_cache_eviction(self) -> None:
        window = self.window()
        frames = []
        for index in range(12):
            buffer = BytesIO()
            Image.new("RGBA", (64, 64), (index * 17, 50, 130, 255)).save(buffer, format="PNG")
            frames.append(Frame(80, index, (Layer("body", buffer.getvalue(), image_size=(64, 64)),)))
        clip = Clip("共用壓縮來源", tuple(frames), source_viewport=(0, 0, 64, 64))
        window.preview._image_cache_limit = 2 * 64 * 64 * 4
        with patch("dfo_reader.preview._image_to_pixmap", wraps=preview_module._image_to_pixmap) as decoder:
            window.set_clip(clip)
            self.assertEqual(decoder.call_count, 1)
            window.preview.set_zoom(1)
            window.preview.set_checker(False)
            window.preview.set_origin(False)
            for index in range(12):
                window.select_frame(index)
                self.app.processEvents()
                origin = window.preview.scene_origin()
                point = QPoint(round(origin.x() + 32), round(origin.y() + 32))
                color = window.preview.grab().toImage().pixelColor(point)
                self.assertEqual((color.red(), color.green(), color.blue()), (index * 17, 50, 130))
                self.assertLessEqual(window.preview._image_cache_bytes, window.preview._image_cache_limit)
            self.assertEqual(decoder.call_count, 12)
            window.select_frame(0)
            self.assertEqual(decoder.call_count, 13)
            self.assertEqual(len(window._frames), 12)
            self.assertTrue(all(isinstance(frame.layers[0].image, bytes) for frame in clip.frames))

    def test_replay_scene_toggle_keeps_source_coordinates_and_one_bounds_for_all_frames(self) -> None:
        window = self.window()
        scene = Layer("room", pixels("#556677", (40, 40)), 0, 0, "scene")
        interface = Layer("overlay", pixels("#11aa66", (8, 8)), 28, 28, "interface")
        frames = tuple(Frame(None, index, (scene, Layer("body", pixels("#dd2200", (4, 4)),
                                                       10 + index, 10), interface),
                             source_tick=10 + index * 20, preview_duration_ms=20)
                       for index in range(2))
        window.set_clip(Clip("研究角色視野", frames, timing_source="replay_preview",
                             sequence_source="client_replay", source_viewport=(0, 0, 40, 40)))
        self.assertFalse(window.scene_check.isChecked())
        self.assertTrue(window.scene_check.isEnabled())
        fixed_bounds = window.preview.scene_bounds
        window.select_frame(1)
        self.assertEqual(window.preview.scene_bounds, fixed_bounds)
        window.preview.set_zoom(1)
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        window.scene_check.setChecked(True)
        self.app.processEvents()
        self.assertEqual(window.preview.scene_bounds.getRect(), (0., 0., 40., 40.))
        origin = window.preview.scene_origin()
        point = QPoint(round(origin.x() + 31), round(origin.y() + 31))
        self.assertEqual(window.preview.grab().toImage().pixelColor(point).name(), "#11aa66")
        window.scene_check.setChecked(False)
        self.assertEqual(window.preview.scene_bounds, fixed_bounds)
        self.assertEqual((frames[1].layers[1].x, frames[1].layers[1].y), (11, 10))

    def test_unknown_native_timing_is_never_presented_as_source_animation(self) -> None:
        window = self.window()
        clip = Clip("實際圖片表", (
            Frame(None, 4, (Layer("effect", pixels("#d0b020"), -4, -8, "effects"),)),
            Frame(None, 9, (Layer("effect", pixels("#d0b020"), -4, -8, "effects"),)),
        ), timing_source="unknown_native", sequence_source="image_sheet", preview_frame_ms=100)
        window.set_clip(clip)
        self.assertEqual(window.mode_badge.text(), "圖片表瀏覽")
        self.assertIn("非原始動作時長", window.resource_detail.toPlainText())
        self.assertIn("不代表技能動作順序", window.resource_detail.toPlainText())
        self.assertIn("原始動作時長未知", window.clip_subtitle.text())
        self.assertIn("預覽 100 ms", window.frame_readout.text())
        self.assertIn("表內索引 #4", window.frame_readout.text())
        self.assertTrue(window.time_label.text().startswith("預覽 "))
        self.assertFalse(window.clothes_check.isEnabled())
        self.assertTrue(window.effects_check.isEnabled())
        self.assertEqual([frame.duration_ms for frame in clip.frames], [None, None])

    def test_unavailable_skill_clears_prior_clip_and_preserves_readable_source(self) -> None:
        window = self.window()
        window.set_clip(native_clip())
        window.select_frame(1)
        window.play()
        source_url = "https://wiki.dfo-world.com/view/Source_Skill"
        detail = ("公開技能資料；目前原生技能編排與逐姿勢時長尚未解析，沒有可播放序列。\n"
                  "類型：Active\n來源：" + source_url + "\n頁面修訂：123；時間：2026-01-02T03:04:05Z\n"
                  + "候選圖片包（待核實）：尚未驗證實際呼叫。\n" * 40)
        action = Action("public-skill:source:123", "Source Skill", "公開技能", False, detail)
        window._character = Character("public:source", "來源角色")
        window._job = Job("source-job", "來源職業", (action,))
        item = QListWidgetItem(action.label)
        item.setData(Qt.ItemDataRole.UserRole, action)
        window._action_changed(item)
        self.app.processEvents()
        self.assertFalse(window.is_playing)
        self.assertIsNone(window._clip)
        self.assertEqual(window._frames, ())
        self.assertEqual(window.timeline.frame_boundaries, (0,))
        self.assertEqual(window._total_ms, 0)
        self.assertNotIn("240", window.clip_subtitle.text())
        self.assertNotIn("3 張圖片", window.clip_subtitle.text())
        self.assertIn("來源角色", window.clip_subtitle.text())
        self.assertIn("來源職業", window.clip_subtitle.text())
        self.assertEqual(window.time_label.text(), "— / — ms")
        self.assertEqual(window.timeline_title.text(), "時間軸")
        self.assertFalse(window.play_button.isEnabled())
        self.assertFalse(window.clothes_check.isEnabled())
        self.assertFalse(window.effects_check.isEnabled())
        self.assertIs(window.viewer_stack.currentWidget(), window.detail_page)
        self.assertTrue(window.resource_detail.isReadOnly())
        self.assertEqual(window.resource_detail.toPlainText(), detail)
        window.show_source_dialog()
        self.app.processEvents()
        self.assertTrue(window.resource_detail.find(source_url))
        self.assertEqual(window.resource_detail.textCursor().selectedText(), source_url)
        self.assertGreater(window.resource_detail.verticalScrollBar().maximum(), 0)
        self.assertIn(source_url, window.source_detail.toPlainText())
        self.assertIn("無播放序列", window.mode_badge.text())
        window.set_clip(native_clip("另一個來源動畫"))
        self.assertIs(window.viewer_stack.currentWidget(), window.preview)
        self.assertNotIn(source_url, window.resource_detail.toPlainText())
        self.assertIn("DELAY", window.resource_detail.toPlainText())
        self.assertTrue(window.zoom_combo.isEnabled())

    def test_text_input_keeps_spaces_and_cursor_keys(self) -> None:
        window = self.window()
        window.set_clip(native_clip())
        window.resource_tabs.setCurrentWidget(window.local_page)
        window.local_name.setFocus()
        self.app.processEvents()
        QTest.keyClicks(window.local_name, "a b")
        QTest.keyClick(window.local_name, Qt.Key.Key_Left)
        self.assertEqual(window.local_name.text(), "a b")
        self.assertEqual(window.local_name.cursorPosition(), 2)
        self.assertFalse(window.is_playing)
        self.assertEqual(window.current_frame_index, 0)

    def test_new_selection_cancels_stale_load_without_blocking_gui(self) -> None:
        gate = threading.Event()
        entered = threading.Event()

        class DelayedReader:
            def scan(self, root, progress):
                return catalog(Action("old", "舊選擇"), Action("new", "新選擇"))

            def load_clip(self, character, job, action, progress):
                if action == "old":
                    entered.set()
                    gate.wait(2)
                    progress("stale read completed")  # cancellation point
                return native_clip(action)

        window = self.window(DelayedReader())
        main_thread = threading.get_ident()
        display_threads: list[int] = []
        display_clip = window.set_clip

        def record_display_thread(clip, **kwargs):
            display_threads.append(threading.get_ident())
            display_clip(clip, **kwargs)

        window.set_clip = record_display_thread
        try:
            window.scan()
            self.wait_until(entered.is_set)
            window.action_list.setCurrentRow(1)
            self.wait_until(lambda: window._clip is not None and window._clip.label == "new")
            self.assertEqual(window.current_frame_index, 0)
            gate.set()
            self.wait_until(lambda: not window._workers)
            self.assertEqual(window._clip.label, "new")
            self.assertNotEqual(window.status_label.text(), "stale read completed")
            self.assertEqual(display_threads, [main_thread])
        finally:
            gate.set()

    def test_image_sheet_variant_loads_once_without_changing_action_selection(self) -> None:
        calls: list[str] = []

        class VariantReader:
            def scan(self, root, progress):
                return catalog()

            def load_clip(self, character, job, action, progress):
                calls.append(action)
                clip = native_clip(action)
                clip.variants = (Choice("archive::one", "one.img"), Choice("archive::two", "two.img"))
                clip.selected_variant = "archive::two" if action.endswith("::two") else "archive::one"
                return clip

        window = self.window(VariantReader())
        window.scan()
        self.wait_until(lambda: window._clip is not None)
        self.assertEqual(calls, ["archive"])
        self.assertEqual(window.sheet_combo.count(), 2)
        window.sheet_combo.setCurrentIndex(1)
        self.wait_until(lambda: window._clip is not None and window._clip.selected_variant == "archive::two")
        self.assertEqual(calls, ["archive", "archive::two"])
        action = window.action_list.currentItem().data(Qt.ItemDataRole.UserRole)
        self.assertEqual(action.id, "archive")
        self.assertEqual(window.sheet_combo.currentText(), "two.img")

    def studio_window(self, service: StudioService | None = None) -> MainWindow:
        window = self.window(service or StudioService())
        window._scan_complete(0, studio_catalog())
        self.wait_until(lambda: window._clip is not None and window.basic_action_list.count() == 4 and not window._workers)
        return window

    def click_segment(self, window: MainWindow, index: int, modifier=Qt.KeyboardModifier.NoModifier) -> None:
        segment = window.timeline.segments[index]
        QTest.mouseClick(window.timeline.viewport(), Qt.MouseButton.LeftButton, modifier,
                         QPoint(round(window.timeline.x_at_time(segment.start_ms)), window.timeline.KEY_Y))
        self.app.processEvents()

    def test_studio_separates_base_actions_and_all_pose_indices_without_sheet_playback(self) -> None:
        service = StudioService()
        window = self.studio_window(service)
        self.assertEqual(window.action_list.count(), 1)
        self.assertEqual(window.action_list.item(0).text(), "系統技能")
        self.assertEqual(window.basic_action_list.count(), 4)
        self.assertEqual(service.loaded[0][1], "base:idle")
        self.assertNotIn("body-sheet", [action for _, action, _ in service.loaded])
        self.assertTrue(window.is_playing)  # v0.6.2 opens the timed basic demo automatically.
        window.slice_index.setValue(7)
        window.show_selected_slice()
        self.wait_until(lambda: window._clip is not None and window._clip.sequence_source == "image_slice")
        self.assertEqual(len(window._frames), 1)
        self.assertEqual(window._frames[0].image_index, 7)
        self.assertFalse(window.play_button.isEnabled())
        window.play()
        self.assertFalse(window.is_playing)
        self.assertIn("單張索引", window.mode_summary.text())

    def test_wardrobe_changes_real_pixels_per_slot_and_presets_reload_for_the_same_character(self) -> None:
        window = self.studio_window()
        window.preview.set_zoom(8)
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        self.app.processEvents()
        origin = window.preview.scene_origin()
        pants_point = QPoint(round(origin.x()), round(origin.y() - 8 * 8))
        self.assertEqual(window.preview.grab().toImage().pixelColor(pants_point).name(), "#b84040")
        window._choose_wardrobe_item("pants", "archer:pants:1")
        self.wait_until(lambda: bool(window._frames) and any(layer.name == "pants" and "pants1.img" in layer.source
                                   for layer in window._frames[0].layers) and not window._workers)
        window.preview.set_zoom(8)
        self.assertEqual(window.preview.grab().toImage().pixelColor(pants_point).name(), "#2868bf")
        window._toggle_wardrobe_slot("pants")
        self.wait_until(lambda: bool(window._frames) and all(layer.name != "pants" for layer in window._frames[0].layers) and not window._workers)
        self.assertTrue(any(layer.name == "coat" for layer in window._frames[0].layers))
        window.save_outfit_preset("藍色下裝搭配")
        preset = window._session.wardrobe_presets[0]
        self.assertFalse(preset.state.slots["pants"].enabled)
        self.assertEqual(preset.state.slots["pants"].item_id, "archer:pants:1")
        window.wardrobe_panel.disable_all()
        self.wait_until(lambda: bool(window._frames) and all(layer.kind != "clothes" for layer in window._frames[0].layers) and not window._workers)
        self.assertFalse(window.wardrobe_panel.mod_button.isEnabled())
        self.assertEqual(len(window._frames[0].layers), 1)
        self.assertTrue(window._outfit["skin"]["enabled"])
        self.assertIsNone(window._outfit["skin"]["item_id"])
        window.wardrobe_toggle.setChecked(False)
        self.assertFalse(window.wardrobe_host.isVisible())
        window.wardrobe_toggle.setChecked(True)
        window._flush_wardrobe_state()
        reloaded = self.window(StudioService())
        reloaded._scan_complete(0, studio_catalog())
        self.wait_until(lambda: reloaded._clip is not None and not reloaded._workers)
        self.assertEqual(reloaded.wardrobe_panel.preset_combo.count(), 2)
        reloaded.wardrobe_panel.preset_combo.setCurrentIndex(1)
        self.wait_until(lambda: reloaded._outfit.get("pants", {}).get("item_id") == "archer:pants:1" and not reloaded._workers)
        self.assertFalse(reloaded._outfit["pants"]["enabled"])
        reloaded.character_combo.setCurrentIndex(1)
        self.wait_until(lambda: reloaded._character_id() == "fighter" and reloaded._clip is not None and not reloaded._workers)
        self.assertEqual(reloaded.wardrobe_panel.preset_combo.count(), 1)
        self.assertTrue(all(state["item_id"] is None or str(state["item_id"]).startswith("fighter:") for state in reloaded._outfit.values()))

    def test_local_action_multiselect_copy_insert_delete_keeps_system_source_unchanged(self) -> None:
        service = StudioService()
        window = self.studio_window(service)
        source = service.sources["archer"]
        source_values = tuple((frame.image_index, frame.duration_ms, tuple(frame.layers)) for frame in source.frames)
        window.delete_selected_segments()
        window.paste_selected_segments()
        self.assertIsNone(window._local_action)
        self.assertFalse(window.segment_duration.isEnabled())
        self.assertEqual(len(window._library.actions), 0)
        window.timeline.setFocus()
        QTest.keyClick(window.timeline, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier)
        self.wait_until(lambda: window._local_action is not None and window._clip.sequence_source == "local_action" and not window._workers)
        self.assertEqual(len(window._local_action.segments), 3)
        self.assertTrue(window.segment_duration.isEnabled())
        self.click_segment(window, 0)
        self.click_segment(window, 2, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(window.timeline.selected_segment_indices, (0, 2))
        QTest.keyClick(window.timeline, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        copied = projects.clipboard_from_json(QApplication.clipboard().text())
        self.assertEqual([(segment.image_index, segment.duration_ms) for segment in copied.segments], [(0, 80), (2, 240)])
        self.click_segment(window, 1)
        QTest.keyClick(window.timeline, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.wait_until(lambda: len(window._local_action.segments) == 5 and len(window._frames) == 5 and not window._workers)
        self.assertEqual([(segment.image_index, segment.duration_ms) for segment in window._local_action.segments],
                         [(0, 80), (1, 160), (0, 80), (2, 240), (2, 240)])
        self.assertEqual(window.timeline.selected_segment_indices, (2, 3))
        QTest.keyClick(window.timeline, Qt.Key.Key_Delete)
        self.wait_until(lambda: len(window._local_action.segments) == 3 and len(window._frames) == 3 and not window._workers)
        self.click_segment(window, 0)
        self.click_segment(window, 2, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(window.timeline.selected_segment_indices, (0, 1, 2))
        self.click_segment(window, 0)
        window.segment_image_index.setValue(7)
        window.segment_duration.setValue(400)
        window.apply_segment_changes()
        self.wait_until(lambda: window._frames[0].image_index == 7 and window._frames[0].duration_ms == 400 and not window._workers)
        self.assertAlmostEqual(window.timeline.segment_rect(0).width() / window.timeline.segment_rect(1).width(), 2.5)
        self.assertEqual(tuple((frame.image_index, frame.duration_ms, tuple(frame.layers)) for frame in source.frames), source_values)
        self.assertEqual([frame.duration_ms for frame in source.frames], [80, 160, 240])
        window.local_name.setText("我的步行")
        window.save_local_action()
        self.wait_until(lambda: window._clip.label == "我的步行" and not window._workers)
        self.assertEqual(window.library_store.load().actions[0].label, "我的步行")

    def test_missing_saved_outfit_item_disables_slot_and_reports_it_without_substitution(self) -> None:
        window = self.studio_window()
        outfit = window.wardrobe_panel.outfit
        outfit["pants"] = {"enabled": True, "item_id": "archer:pants:missing"}
        preset = projects.new_outfit_preset("archer", "舊資料搭配", outfit)
        window._library = window._library.upsert_preset(preset)
        window._refresh_outfit_presets()
        window._select_outfit_preset(preset.id)
        self.wait_until(lambda: bool(window._frames) and not window._workers)
        self.assertFalse(window._wardrobe_state.slots["pants"].enabled)
        self.assertEqual(window._wardrobe_state.slots["pants"].item_id, "archer:pants:missing")
        self.assertEqual(window._outfit["pants"], {"enabled": False, "item_id": None})
        self.assertTrue(all(layer.name != "pants" for layer in window._frames[0].layers))
        self.assertIn("缺少", window.wardrobe_panel.summary.text())
        self.assertIn("缺少", window.edit_status.text())
        self.assertEqual(window._library.presets[0].outfit["pants"]["item_id"], "archer:pants:missing")

    def test_recording_keeps_original_outfit_and_only_local_duplicate_allows_wardrobe(self) -> None:
        window = self.studio_window()
        sheet = window._pose_tables[0].id
        replay = Clip("錄製來源", (Frame(None, 0, (Layer("body", pixels("#447799")),), 2,
                                              source_tick=25, preview_duration_ms=50, body_sheet_id=sheet),),
                      timing_source="replay_preview", sequence_source="client_replay", body_sheet_id=sheet)
        window.set_clip(replay)
        self.assertFalse(window.wardrobe_panel.isEnabled())
        self.assertIn("保留原套裝", window.wardrobe_panel.summary.text())
        window.duplicate_current_action()
        self.wait_until(lambda: window._local_action is not None and window._clip.sequence_source == "local_action" and not window._workers)
        self.assertTrue(window.wardrobe_panel.isEnabled())
        self.assertIsNone(window._local_action.segments[0].source_duration_ms)
        self.assertEqual(replay.frames[0].duration_ms, None)

    def test_local_new_action_insert_pose_cross_character_clipboard_and_input_shortcuts(self) -> None:
        window = self.studio_window()
        window.local_name.setText("新建測試")
        window.create_local_action()
        self.assertEqual(len(window._local_action.segments), 0)
        self.assertEqual(len(window._frames), 0)
        self.assertEqual(window.frame_readout.text(), "尚無本機段落")
        self.assertEqual(window.time_label.text(), "0 / 0 ms")
        window.slice_index.setValue(5)
        window.insert_selected_slice()
        self.wait_until(lambda: len(window._frames) == 1 and not window._workers)
        self.assertEqual(window._local_action.segments[0].image_index, 5)
        self.assertEqual(window._local_action.segments[0].duration_ms, 100)
        window.slice_index.setValue(6)
        window.show_selected_slice()
        self.wait_until(lambda: window._clip.sequence_source == "image_slice" and not window._workers)
        self.assertTrue(window.slice_insert_button.isEnabled())
        window.insert_selected_slice()
        self.wait_until(lambda: window._local_action is not None and len(window._frames) == 2 and not window._workers)
        self.assertEqual([segment.image_index for segment in window._local_action.segments], [5, 6])
        window.timeline.setFocus()
        window.copy_selected_segments()
        window.local_name.setFocus()
        window.local_name.setText("輸入框文字")
        window.local_name.selectAll()
        self.app.processEvents()
        QTest.keyClick(window.local_name, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(QApplication.clipboard().text(), "輸入框文字")
        QTest.keyClick(window.local_name, Qt.Key.Key_Delete)
        self.assertEqual(window.local_name.text(), "")
        self.assertEqual(len(window._local_action.segments), 2)
        window.segment_duration.setFocus()
        window.segment_duration.selectAll()
        QTest.keyClick(window.segment_duration, Qt.Key.Key_Delete)
        self.assertEqual(len(window._local_action.segments), 2)
        window.timeline.setFocus()
        window.copy_selected_segments()
        window.character_combo.setCurrentIndex(1)
        self.wait_until(lambda: window._character_id() == "fighter" and window._clip is not None and not window._workers)
        window.local_name.clear()
        window.create_local_action()
        self.assertEqual(window.my_action_list.count(), 1)
        before = window._local_action
        window.paste_selected_segments()
        self.assertEqual(window._local_action, before)
        self.assertIn("另一個角色", window.edit_status.text())
        self.assertEqual(len(window._library.actions), 2)


if __name__ == "__main__":
    unittest.main()
