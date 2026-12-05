"""Skill view restoration, fixed source appearance and traceable job defaults."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import threading
import unittest

from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from test_ui_v064 import OverlayService
import test_ui_v063 as v063
from dfo_reader import wardrobe_state as states
from dfo_reader.contracts import Action, CatalogSnapshot, Character, Clip, Frame, Job
from dfo_reader.job_outfits import JobOutfitOption, options_for_character
from dfo_reader.skill_learning import SkillLearningPanel
from dfo_reader.ui import MainWindow


def jobs():
    actions = (Action("A", "技能 A"), Action("B", "技能 B"))
    return (Job("archer", "基礎", actions), Job("advanced", "職業示範", actions), Job("unknown", "待核實職業", actions))


class RetainedService(OverlayService):
    def __init__(self):
        super().__init__()
        self.cache = {}
        self.source_loads = []
        self.active_clips = ()
        self.maintenance_calls = 0
        self.job_threads = []
        self.custom_outfits = []
        self.job_references = {}

    def skill_clip_cache_key(self, character_id, job_id, action_id, variant_id=""):
        return (character_id, job_id, variant_id or action_id)

    def get_cached_skill_clip(self, key):
        return self.cache.get(key)

    def set_active_skill_clips(self, clips):
        self.active_clips = tuple(clips)

    def maintain_skill_cache(self):
        self.maintenance_calls += 1

    def load_clip(self, character_id, job_id, action_id, progress=None, *, outfit=None):
        key = self.skill_clip_cache_key(character_id, job_id, action_id)
        if outfit is None and key in self.cache:
            return self.cache[key]
        self.source_loads.append((action_id, deepcopy(outfit)))
        clip = Clip(str(action_id), tuple(Frame(duration, index, self._layers(character_id, index, outfit), index)
            for index, duration in enumerate((0, 1200, 1800))), body_sheet_id=f"{character_id}.npk::body.img")
        clip.variants = ({"id": "A", "label": "A"}, {"id": "A2", "label": "A2"}) if action_id in ("A", "A2") else ()
        clip.selected_variant = action_id
        clip._skill_cache_key = key
        if outfit is None:
            self.cache[key] = clip
        return clip

    def job_outfit_options(self, character_id, job_id="", progress=None):
        self.job_threads.append((job_id, threading.get_ident()))
        wardrobe = self.wardrobe(character_id)
        outfit = deepcopy(wardrobe.default_outfit)
        outfit["coat"] = {"enabled": True, "item_id": "archer:coat:1"}
        option = JobOutfitOption("advanced-demo", "advanced", "職業示範 · 客戶端技能示範搭配", True,
            outfit=outfit, source_paths=("fixture.rep::avatar/coat1.img",), kind="recorded_job_outfit",
            character_id=character_id, source_key=wardrobe.source_key)
        if job_id == "advanced":
            self.job_references[option.id] = option
        return options_for_character(wardrobe, jobs(), references=tuple(self.job_references.values()))

    def build_custom_clip(self, character_id, definition, outfit=None, **kwargs):
        self.custom_outfits.append(deepcopy(outfit))
        return super().build_custom_clip(character_id, definition, outfit=outfit)


class UiV065Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v063.UiV063Tests.setUp
    tearDown = v063.UiV063Tests.tearDown
    wait = v063.UiV063Tests.wait

    def window(self, service=None, *, job=0, settings_name=None):
        service = service or RetainedService()
        self.services.append(service)
        path = Path(self.temporary.name) / (settings_name or f"v065-{len(self.windows)}.ini")
        window = MainWindow(service, root="fixture", auto_scan=False,
                            settings=QSettings(str(path), QSettings.IniFormat))
        self.windows.append(window)
        window.resize(1366, 768)
        window.show()
        window._scan_complete(0, CatalogSnapshot("fixture", (Character("archer", "測試角色", jobs()),), source_key="fixture-source"))
        self.wait(lambda: window._wardrobe is not None and not window._workers)
        if job:
            window.job_combo.setCurrentIndex(job)
            self.wait(lambda: window._wardrobe is not None and not window._workers)
        return window

    def load(self, window, action="A", **kwargs):
        window._request_clip(action, action, **kwargs)
        self.wait(lambda: not window._workers)
        self.assertIsNotNone(window._clip)
        return window._clip

    def test_source_appearance_stays_fixed_while_local_copy_uses_selected_outfit_and_source_times(self):
        window = self.window()
        source = self.load(window)
        window.pause()
        before = tuple(frame.duration_ms for frame in source.frames)
        calls = len(window.service.source_loads)
        window._choose_wardrobe_item("coat", "archer:coat:1")
        self.wait(lambda: not window._workers)
        self.assertIs(window._clip, source)
        self.assertEqual(len(window.service.source_loads), calls)
        self.assertIsNone(window.service.source_loads[-1][1])
        self.assertIn("技能使用來源搭配", window.wardrobe_panel.summary.text())
        self.assertTrue(window.wardrobe_panel.isEnabled())
        window.copy_character_to_local_action()
        self.wait(lambda: not window._workers)
        self.assertEqual(window._source_kind, "local")
        self.assertEqual(window.service.custom_outfits[-1]["coat"]["item_id"], "archer:coat:1")
        self.assertEqual(tuple(frame.duration_ms for frame in source.frames), before)
        self.assertEqual(tuple(segment.duration_ms for segment in window._local_action.segments), before)
        self.assertFalse(any("effects" == layer.kind for frame in window._frames for layer in frame.layers))

    def test_a_b_a_restores_pause_time_selection_layers_tracks_camera_and_variant(self):
        window = self.window()
        self.load(window)
        window.pause()
        index = window.variant_combo.findData("A2")
        window.variant_combo.setCurrentIndex(index)
        self.wait(lambda: not window._workers)
        source = window._clip
        window.pause()
        window.seek_time(1735)
        window.timeline.set_selection((0, 2), anchor=2, explicit=True)
        window.timeline.set_group_collapsed("clothes", False)
        hidden = window.timeline.layer_tracks[0]["key"]
        window.timeline.set_track_visible(hidden, False)
        window.clothes_check.setChecked(False)
        window.effects_check.setChecked(False)
        window.scene_check.setChecked(True)
        window.timeline_zoom.setValue(275)
        window.preview._zoom = 2.5
        window.preview._camera_center = QPointF(31, 47)
        window.speed_combo.setCurrentIndex(window.speed_combo.findData(0.5))
        self.load(window, "B")
        window.pause()
        self.load(window, "A")
        self.assertIs(window._clip, source)
        self.assertEqual(window._clip.selected_variant, "A2")
        self.assertFalse(window.is_playing)
        self.assertEqual(window.current_position_ms, 1735)
        self.assertEqual(window.timeline.selected_segment_indices, (0, 2))
        self.assertEqual(window.timeline._selection_anchor, 2)
        self.assertEqual(window.timeline.hidden_tracks, (hidden,))
        self.assertNotIn("clothes", window.timeline._collapsed_groups)
        self.assertFalse(window.clothes_check.isChecked())
        self.assertFalse(window.effects_check.isChecked())
        self.assertTrue(window.scene_check.isChecked())
        self.assertEqual(window.timeline_zoom.value(), 275)
        self.assertEqual(window.preview._zoom, 2.5)
        self.assertEqual(window.preview._camera_center, QPointF(31, 47))
        self.assertEqual(window.speed_combo.currentData(), 0.5)

    def test_playing_state_survives_raw_local_and_job_transitions_and_pixel_eviction(self):
        window = self.window()
        self.load(window)
        window.seek_time(500)
        window.play()
        window._pose_autoplay_changed(True)
        self.wait(lambda: window._source_kind == "slice")
        window._pose_autoplay_changed(False)
        self.wait(lambda: not window._workers)
        self.load(window)
        self.assertTrue(window.is_playing)
        self.assertGreaterEqual(window.current_position_ms, 500)
        window.pause()
        window.seek_time(780)
        self.load(window, "B")
        window.service.cache.pop(("archer", "archer", "A"))
        self.load(window)
        self.assertFalse(window.is_playing)
        self.assertEqual(window.current_position_ms, 780)
        self.assertEqual([row[0] for row in window.service.source_loads].count("A"), 2)
        window.play()
        window.job_combo.setCurrentIndex(1)
        self.wait(lambda: not window._workers)
        window.job_combo.setCurrentIndex(0)
        self.wait(lambda: not window._workers)
        self.load(window)
        self.assertTrue(window.is_playing)

    def test_active_pin_set_and_timer_maintenance_clear_on_close(self):
        window = self.window()
        clip = self.load(window)
        self.assertIn(clip, window.service.active_clips)
        window._poll_runtime_budget()
        self.assertGreater(window.service.maintenance_calls, 0)
        window._clear_clip()
        self.assertEqual(window.service.active_clips, ())
        self.load(window)
        window.close()
        self.assertEqual(window.service.active_clips, ())
        self.assertTrue(all(not isinstance(item, Clip) for view in window._skill_views.values() for item in view.values()))

    def test_current_job_initialization_reset_prior_and_custom_job_switch(self):
        window = self.window(job=1)
        self.assertEqual(window._outfit["coat"]["item_id"], "archer:coat:1")
        self.assertTrue(all(thread != threading.get_ident() for _, thread in window.service.job_threads))
        window._choose_wardrobe_item("coat", "archer:coat:0")
        window._toggle_wardrobe_slot("cap")
        chosen = deepcopy(window._wardrobe_state)
        window.job_combo.setCurrentIndex(0)
        self.wait(lambda: not window._workers)
        window.job_combo.setCurrentIndex(1)
        self.wait(lambda: not window._workers)
        self.assertEqual(window._wardrobe_state, chosen)
        window._default_wardrobe()
        self.wait(lambda: not window._workers)
        self.assertEqual(window._outfit["coat"]["item_id"], "archer:coat:1")
        prior = window._wardrobe_state.slots["coat"]
        window.job_combo.setCurrentIndex(0)
        self.wait(lambda: not window._workers)
        window.job_combo.setCurrentIndex(1)
        self.wait(lambda: not window._workers)
        self.assertEqual(window._wardrobe_state.slots["coat"].previous_item_id, prior.previous_item_id)
        window._toggle_wardrobe_default("coat")
        self.assertEqual(window._outfit["coat"]["item_id"], "archer:coat:0")
        self.assertEqual(window._wardrobe_state.slots["cap"].previous_enabled, chosen.slots["cap"].enabled)

    def test_legacy_saved_preset_and_missing_sources_keep_explicit_choices(self):
        window = self.window()
        wardrobe = window._wardrobe
        saved = states.new_character_state(wardrobe)
        default = next(row for row in window.service.job_outfit_options("archer", "advanced") if row.id == "advanced-demo")
        preset = states.new_wardrobe_preset(saved, "已存基礎搭配")
        restored, automatic = window._restore_job_wardrobe(wardrobe, saved, default, None, (preset,))
        self.assertFalse(automatic)
        self.assertEqual(restored.state, saved)
        hidden = states.toggle_visible(saved, "cap")
        restored, automatic = window._restore_job_wardrobe(wardrobe, hidden, default, None)
        self.assertFalse(automatic)
        self.assertEqual(restored.state, hidden)
        restored, automatic = window._restore_job_wardrobe(wardrobe, saved, default, None)
        self.assertTrue(automatic)
        self.assertEqual(restored.state.slots["coat"].item_id, "archer:coat:1")

    def test_overlay_base_job_custom_order_unknown_disabled_and_pose_zero(self):
        window = self.window(job=1)
        window.save_outfit_preset("自訂測試")
        self.wait(lambda: not window._workers)
        window.show_pose_outfit_template()
        self.wait(lambda: not window._workers)
        panel = window.pose_template_panel
        keys = [tuple(panel.options.item(index).data(Qt.ItemDataRole.UserRole)) for index in range(panel.options.count())]
        self.assertEqual(keys[0], ("base", ""))
        self.assertEqual(keys[1], ("job", "advanced-demo"))
        self.assertEqual(keys[-1][0], "preset")
        unknown = panel.options.item(2)
        self.assertFalse(unknown.flags() & Qt.ItemFlag.ItemIsEnabled)
        self.assertIn("待核實", unknown.text())
        self.assertTrue(all(call[2] == (0,) for call in window.service.preview_calls))
        self.assertTrue(window._save_pose_outfit_template("base", label="明確基礎"))
        self.wait(lambda: not window._workers)
        self.assertEqual(window._pose_outfit["coat"]["item_id"], "archer:coat:0")
        self.assertEqual(window._outfit["coat"]["item_id"], "archer:coat:1")

    def test_skill_entry_and_icon_failures_are_distinguished_without_hiding_other_icons(self):
        window = self.window()
        self.assertEqual(window.skill_button.text(), "技能")
        self.assertFalse(window.skill_button.icon().isNull())
        panel = window.skill_learning
        panel.set_catalog({"nodes": (
            {"action_id": "real", "label": "本地", "required_level": 20, "icon": window._default_skill_icon(), "icon_kind": "local_script_icon"},
            {"action_id": "bad", "label": "破損", "required_level": 40, "icon": b"invalid image", "icon_kind": "local_script_icon"},
            {"action_id": "missing", "label": "未取得", "required_level": 60},
        )})
        self.assertEqual(panel.windowTitle(), "技能")
        self.assertFalse(panel.tiles["real"].icon().isNull())
        self.assertEqual(panel.tiles["bad"].property("iconDecodeStatus"), "decode_error")
        self.assertIn("讀取失敗", panel.tiles["bad"].property("iconAvailability"))
        self.assertEqual(panel.tiles["missing"].property("iconDecodeStatus"), "missing")


if __name__ == "__main__":
    unittest.main()
