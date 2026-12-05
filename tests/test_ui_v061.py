"""v0.6.1 sourced compact learning, scoped FX previews and simultaneous tracks."""
import hashlib
from dataclasses import replace
import threading
import unittest
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_ui import pixels
import test_ui_v05 as v05
from dfo_reader import action_projects as projects
from dfo_reader.contracts import Action, Clip, Frame, Layer, RenderTransform, ThumbnailCell
from dfo_reader.preview import PreviewWidget, layer_track_key


class IconService(v05.PreviewService):
    def __init__(self):
        super().__init__()
        self.prepared = []
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.gate.set()

    def skill_actions(self, character_id, job_id, progress=None, *, verify=True):
        return tuple(Action(name, name, "公開技能") for name in ("native", "wiki", "missing"))

    def skill_tree(self, character_id, job_id, progress=None, *, verify=True):
        return {"nodes": ({"id": "native", "label": "Native active", "required_level": 1,
                           "skill_type": "Active", "icon_ref": {"source_kind": "pixel_verified_native_icon"}},
                          {"id": "wiki", "label": "Wiki passive long name retains exact source attribution",
                           "required_level": 20, "skill_type": "Passive", "icon_ref": None, "playback_status": "metadata_only"},
                          {"id": "missing", "label": "Unknown original icon", "required_level": None,
                           "level_text": "not parsed", "skill_type": "", "icon_ref": None}),
                "native_layout_verified": False, "groups": (), "notes": (), "source_paths": ("fixture",)}

    def prepare_skill_icons(self, character_id, action_ids, progress=None):
        self.prepared.append((tuple(action_ids), threading.get_ident()))
        self.entered.set()
        while not self.gate.wait(.005):
            if progress:
                progress("fixture icon metadata pending")

    def skill_icon(self, character_id, action_id, progress=None):
        if action_id == "missing":
            return ThumbnailCell(action_id, action_id, status="unavailable", icon_kind="unverified_skill_icon")
        kind = "wiki_reference_icon" if action_id == "wiki" else "pixel_verified_native_icon"
        return ThumbnailCell(action_id, action_id, pixels("#9944aa", (32, 32)), icon_kind=kind,
            source_paths=("https://wiki.example/Skill", "https://wiki.example/Original.png") if action_id == "wiki" else ("fixture::native.img#4",),
            notes=("Wiki reference, revision 17; original image SHA256 fixture",) if action_id == "wiki" else ())


class StudioV061Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v05.StudioV05Tests.setUp
    tearDown = v05.StudioV05Tests.tearDown
    wait = v05.StudioV05Tests.wait
    window = v05.StudioV05Tests.window

    def test_embedded_five_level_columns_keep_compact_icons_types_and_unknown_levels(self):
        window = self.window(IconService())
        window.show_skill_learning()
        self.wait(lambda: not window._workers)
        panel = window.skill_learning
        model = dict(panel._model)
        nodes = list(model["nodes"])
        for level in (21, 40, 41, 60, 61, 80, 81, 100, 101):
            nodes.append({"id": str(level), "label": "Sourced " + str(level), "required_level": level,
                          "skill_type": "Active"})
        model["nodes"] = nodes
        nodes.append({"id": "hidden-active", "label": "Metadata active", "required_level": 1,
                      "skill_type": "Active", "playback_status": "metadata_only"})
        panel.set_catalog(model)
        self.app.processEvents()
        self.assertFalse(panel.isWindow())
        self.assertIs(window.side_panel.currentWidget(), panel)
        self.assertEqual([label.text() for label in panel.bucket_headers], ["1–20", "21–40", "41–60", "61–80", "81–100"])
        self.assertEqual((panel.tiles["native"].width(), panel.tiles["native"].height()), (48, 53))
        self.assertEqual(panel.tiles["native"].iconSize().width(), 32)
        self.assertEqual(panel.tiles["native"].property("levelBucket"), panel.tiles["wiki"].property("levelBucket"))
        self.assertEqual(panel.tiles["native"].property("skillType"), "active")
        self.assertEqual(panel.tiles["wiki"].property("skillType"), "passive")
        self.assertIn("尚無可播放來源", panel.tiles["wiki"].toolTip())
        self.assertNotIn("hidden-active", panel.tiles)
        self.assertEqual(panel.tiles["missing"].property("skillType"), "unknown")
        self.assertEqual(panel.tiles["missing"].property("levelBucket"), -1)
        self.assertEqual(panel.tiles["101"].property("levelBucket"), -1)
        for level, bucket in ((21, 1), (40, 1), (41, 2), (60, 2), (61, 3), (80, 3), (81, 4), (100, 4)):
            self.assertEqual(panel.tiles[str(level)].property("levelBucket"), bucket)
        self.assertIn("Wiki 參考圖示", panel.tiles["wiki"].toolTip())
        self.assertIn("https://wiki.example/Original.png", panel.tiles["wiki"].toolTip())
        self.assertNotIn("原始來源圖示", panel.tiles["wiki"].toolTip())
        self.assertEqual(panel.scroll.horizontalScrollBar().maximum(), 0)
        window.wardrobe_toggle.setChecked(True)
        self.assertIs(window.side_panel.currentWidget(), window.wardrobe_host)
        self.assertFalse(window.skill_button.isChecked())

    def test_icon_metadata_runs_in_worker_and_partial_cards_remain_accessible(self):
        service = IconService()
        window = self.window(service, show=False)
        window._skill_learning_model = None
        service.entered.clear()
        service.gate.clear()
        try:
            window.show_skill_learning()
            window.show()
            self.wait(lambda: service.entered.is_set() and window._skill_learning_model is not None
                      and window._skill_learning_model["nodes"][0].get("icon_status", "").startswith("圖示讀取中"))
            self.assertNotEqual(service.prepared[-1][1], threading.get_ident())
            self.assertTrue(window.skill_learning.tiles["wiki"].icon().isNull())
            self.assertIn("Wiki passive long name", window.skill_learning.tiles["wiki"].accessibleName())
            window.skill_learning.select_action("wiki")
        finally:
            service.gate.set()
        self.wait(lambda: not window._workers)
        self.assertFalse(window.skill_learning.tiles["wiki"].icon().isNull())
        self.assertTrue(window.skill_learning.tiles["wiki"].isChecked())
        self.assertEqual(window.skill_learning.tiles["wiki"].property("skillType"), "passive")
        self.assertIn("原始 1", window.skill_learning.status.text())
        self.assertIn("Wiki 參考 1", window.skill_learning.status.text())

    def test_only_reviewed_clothing_glow_uses_corrected_composition(self):
        window = self.window()
        glow = Image.new("RGBA", (12, 12), (0, 0, 0, 255))
        glow.paste((20, 80, 255, 255), (4, 4, 8, 8))
        original = hashlib.sha256(glow.tobytes()).hexdigest()
        layers = (
            Layer("body black", pixels("black", (3, 3)), -8, 0, source="body.img#IMG0"),
            Layer("coat black", pixels("black", (3, 3)), -4, 0, "clothes", "coat.img#IMG0"),
            Layer("reviewed glove", glow, 0, 0, "clothes", "pinned glow.img#IMG6", preview_composition="glow"))
        clip = Clip("Scoped clothing glow", (Frame(None, 0, layers),))
        window.set_clip(clip)
        window.preview.set_checker(False)
        window.preview.set_origin(False)
        window.preview.set_dark_background(True)
        window.preview.set_zoom(4)
        def color(x, y):
            point = window.preview.scene_origin() + QPointF(x * 4, y * 4)
            return window.preview.grab().toImage().pixelColor(point.toPoint()).name()
        self.assertEqual(color(1, 1), "#263445")
        self.assertEqual(color(-7, 1), "#000000")
        self.assertEqual(color(-3, 1), "#000000")
        self.assertNotEqual(color(6, 6), "#263445")
        window.preview.set_effect_composition("rgba")
        self.assertEqual(color(1, 1), "#000000")
        self.assertEqual(hashlib.sha256(glow.tobytes()).hexdigest(), original)
        self.assertEqual(clip.frames[0].layers[-1].kind, "clothes")

    def test_guarded_quarter_preview_meets_without_axis_double_opacity(self):
        preview = PreviewWidget()
        preview.resize(400, 300)
        texture = Image.new("RGBA", (5, 5), (128, 128, 128, 128))
        layer = Layer("reviewed quarter", texture, 0, 0, "effects", "pinned-quarter.img#IMG0",
                      RenderTransform(1, 1, -4, -4), preview_geometry="quadrants_xy")
        frame = Frame(None, 0, (layer,))
        original = texture.tobytes(), layer.render_transform
        preview.set_clip((frame,))
        preview.set_checker(False)
        preview.set_origin(False)
        preview.set_dark_background(True)
        preview.set_zoom(8)
        preview.set_effect_composition("screen")
        def color(x, y):
            point = preview.scene_origin() + QPointF(x * 8, y * 8)
            return preview.grab().toImage().pixelColor(point.toPoint()).getRgb()
        colors = [color(x, y) for x, y in ((-.5, -.5), (.5, -.5), (-.5, .5), (.5, .5), (-1.5, -1.5))]
        self.assertEqual(len(set(colors)), 1, colors)
        self.assertNotEqual(colors[0][:3], (38, 52, 69))
        preview.set_effect_composition("rgba")
        self.assertEqual(color(2.5, 2.5)[:3], (38, 52, 69))
        self.assertEqual(len(preview._frames[0].layers), 1)
        self.assertEqual((texture.tobytes(), layer.render_transform), original)
        preview.close()

    def test_tracks_share_time_axis_and_visibility_never_rewrites_source(self):
        window = self.window()
        frames = tuple(Frame(duration, index, (
            Layer("body", pixels("red"), index * 3, 0, source=f"body.img#IMG{index}"),
            Layer("coat", pixels("green"), index * 3, 0, "clothes", f"coat.img#IMG{index}"),
            Layer("FX", pixels("blue"), 40, 0, "effects", f"fx.img#IMG{index}")), index)
            for index, duration in enumerate((30, 70, 100)))
        before = [(f.duration_ms, f.source_index, [(x.x, x.y, x.source) for x in f.layers]) for f in frames]
        window.set_clip(Clip("Simultaneous sources", frames))
        timeline = window.timeline
        self.assertEqual(len(timeline.layer_tracks), 3)
        self.assertEqual(set(timeline._track_groups), {"body", "clothes", "effects"})
        boundaries = timeline.frame_boundaries
        original_height = timeline.height()
        window.preview_timeline_splitter.setSizes([250, 600])
        self.app.processEvents()
        self.assertGreater(timeline.height(), original_height)
        timeline.set_group_collapsed("effects", False)
        self.assertIn(("track", layer_track_key(frames[0].layers[2])), timeline.track_rows)
        timeline.set_track_visible(layer_track_key(frames[0].layers[2]), False)
        self.assertEqual(timeline.frame_boundaries, boundaries)
        self.assertEqual(window.preview._hidden_tracks, frozenset(timeline.hidden_tracks))
        self.assertEqual(len(timeline._frames), 3)
        self.assertEqual([(f.duration_ms, f.source_index, [(x.x, x.y, x.source) for x in f.layers]) for f in frames], before)
        self.assertAlmostEqual(timeline.segment_rect(1).width() / timeline.segment_rect(0).width(), 70 / 30)

    def test_character_button_uses_selected_spans_or_whole_clip_and_filters_fx(self):
        window = self.window()
        frames = tuple(Frame(duration, index, (
            Layer("body", pixels("red"), index * 4, 0, source=f"body.img#IMG{index}"),
            Layer("FX", pixels("blue"), 50, 0, "effects", f"fx.img#IMG{index}")), index,
            source_tick=index * 80) for index, duration in enumerate((30, 70, 100)))
        clip = Clip("Source movement", frames)
        window.set_clip(clip)
        with patch.object(window, "_commit_local_action") as commit:
            self.assertEqual(window.timeline.selected_segment_indices, (0,))
            self.assertFalse(window.timeline.has_explicit_selection)
            QTest.mouseClick(window.copy_character_button, Qt.MouseButton.LeftButton)
            self.assertEqual(len(commit.call_args.args[0].segments), 3)
            window.timeline.set_selection((1,))
            QTest.mouseClick(window.copy_character_button, Qt.MouseButton.LeftButton)
            action = commit.call_args.args[0]
            self.assertEqual(len(action.segments), 1)
            self.assertEqual(action.segments[0].source_first_sample, 1)
            self.assertEqual(action.segments[0].source_ref.layer_filter, "character")
            self.assertEqual(action.segments[0].render_mode, "source_samples")
            window.timeline.set_selection(())
            QTest.mouseClick(window.copy_character_button, Qt.MouseButton.LeftButton)
            whole = commit.call_args.args[0]
            self.assertEqual(len(whole.segments), 3)
            self.assertEqual([segment.source_first_sample for segment in whole.segments], [0, 1, 2])
            self.assertTrue(all(segment.source_ref.layer_filter == "character" for segment in whole.segments))

    def test_local_time_edit_reuses_recording_and_maps_playback_samples_to_authored_span(self):
        class Reuse(v05.PreviewService):
            bases = []
            expected = None
            def build_custom_clip(self, character_id, definition, outfit=None, source_clip=None):
                self.bases.append(source_clip)
                if source_clip is not self.expected:
                    raise AssertionError("The UI lost its retained original source clip")
                duration = definition["frames"][0]["duration_ms"]
                frames = tuple(replace(frame, duration_ms=duration // 2, local_segment_index=0)
                               for frame in source_clip.frames)
                return Clip(definition["label"], frames, duration, timing_source="authored", sequence_source="local_action")
        service = Reuse()
        window = self.window(service)
        body = Layer("body", pixels("red"), source="fixture::body.img#IMG0")
        original = Clip("Recorded source", tuple(Frame(None, index, (body,), 0, index * 80, delay,
            "fixture::body.img") for index, delay in enumerate((40, 60))), timing_source="replay_preview", sequence_source="client_replay")
        service.expected = original
        window.set_clip(original)
        action = projects.duplicate_character_clip(original, window._current_source_ref())
        self.assertEqual(len(action.segments), 1)
        window._request_local_action(action, (0,))
        self.wait(lambda: not window._workers)
        window.select_frame(1)
        self.assertEqual(window.timeline.selected_segment_index, 0)
        self.assertFalse(window.segment_image_index.isEnabled())
        window.segment_duration.setValue(180)
        window.apply_segment_changes()
        self.wait(lambda: not window._workers)
        self.assertEqual(len(service.bases), 2)
        self.assertTrue(all(base is original for base in service.bases))
        self.assertEqual(window._total_ms, 180)
        self.assertEqual(len(window.timeline.segments), 1)
        self.assertEqual(window._local_action.segments[0].source_durations_ms, (None, None))


if __name__ == "__main__":
    unittest.main()
