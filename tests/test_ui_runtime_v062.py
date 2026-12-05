"""Visible asynchronous work, explicit continuous playback and shared runtime policy."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import threading
import unittest

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_ui import pixels
import test_ui_v05 as v05
from dfo_reader import action_projects as projects
from dfo_reader.contracts import Clip, Frame, Layer
from dfo_reader.preview import PreviewWidget, _image_to_pixmap
from dfo_reader.ui import _ReadWorker


class PlaybackService(v05.PreviewService):
    def __init__(self):
        super().__init__()
        self.blocks = []
        self.gates = []
        self.serial = 0

    def block(self):
        entered, gate = threading.Event(), threading.Event()
        self.blocks.append((entered, gate))
        self.gates.append(gate)
        return entered, gate

    def _pending(self, progress):
        self.serial += 1
        serial = self.serial
        if self.blocks:
            entered, gate = self.blocks.pop(0)
            entered.set()
            while not gate.wait(.005):
                if progress:
                    progress("讀取來源圖片 · fixture")
        return serial

    def clip(self, label="Timed fixture", *, sequence="animation_script"):
        return Clip(label, tuple(Frame(1000, index, self._layers("archer", index), index)
                                 for index in range(3)), timing_source="source", sequence_source=sequence,
                    body_sheet_id="archer.npk::body.img", can_override_outfit=True)

    def load_clip(self, character_id, job_id, action_id, progress=None, *, outfit=None):
        serial = self._pending(progress)
        return self.clip(f"Loaded outfit {serial}")

    def apply_recording_outfit(self, character_id, clip, outfit, progress=None):
        serial = self._pending(progress)
        return replace(clip, label=f"Recorded outfit {serial}")

    def build_custom_clip(self, character_id, definition, outfit=None, source_clip=None, progress=None):
        serial = self._pending(progress)
        return replace(self.clip(f"Local outfit {serial}", sequence="local_action"), timing_source="authored")


class RuntimeUiV062Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v05.StudioV05Tests.setUp
    wait = v05.StudioV05Tests.wait
    window = v05.StudioV05Tests.window

    def tearDown(self):
        for service in self.services:
            for gate in getattr(service, "gates", ()):
                gate.set()
        v05.StudioV05Tests.tearDown(self)

    def test_auto_play_is_default_persistent_and_excludes_raw_or_unspecified_sequences(self):
        service = PlaybackService()
        window = self.window(service, settings_name="playback.ini")
        self.assertTrue(window.is_playing)
        for sequence in ("animation_script", "client_replay", "visual_template", "local_action"):
            with self.subTest(sequence=sequence):
                window._load_complete(window._load_generation, service.clip(sequence=sequence))
                self.assertTrue(window.is_playing)
        for sequence in ("image_sheet", "candidate_image_sheet", "image_slice", "metadata_only", "local_animation_references", "unknown"):
            with self.subTest(sequence=sequence):
                window._load_complete(window._load_generation, service.clip(sequence=sequence))
                self.assertFalse(window.is_playing)
                self.assertFalse(window.pose_browser.autoplay_button.isChecked())
        unknown = replace(service.clip(), frames=tuple(replace(frame, duration_ms=None) for frame in service.clip().frames))
        window._load_complete(window._load_generation, unknown)
        self.assertFalse(window.is_playing)
        window.show_runtime_settings()
        window.auto_play_check.setChecked(False)
        window._apply_runtime_settings()
        window._load_complete(window._load_generation, service.clip())
        self.assertFalse(window.is_playing)
        window.close()
        restored = self.window(PlaybackService(), settings_name="playback.ini")
        self.assertFalse(restored._auto_play_continuous)
        self.assertFalse(restored.is_playing)

    def test_recording_outfit_rapid_requests_and_manual_pause_keep_current_position(self):
        service = PlaybackService()
        window = self.window(service)
        window.set_clip(service.clip(sequence="client_replay"))
        window.seek_time(1375)
        window.play()
        entered1, gate1 = service.block()
        window._reload_outfit_clip()
        self.wait(entered1.is_set)
        self.assertTrue(window.is_playing)
        entered2, gate2 = service.block()
        window._reload_outfit_clip()
        self.wait(entered2.is_set)
        window.pause()
        position = window.current_position_ms
        gate2.set()
        self.wait(lambda: window._clip.label.startswith("Recorded outfit"))
        label = window._clip.label
        self.assertFalse(window.is_playing)
        self.assertAlmostEqual(window.current_position_ms, position, delta=1.)
        gate1.set()
        self.wait(lambda: not window._workers)
        self.assertEqual(window._clip.label, label)
        self.assertFalse(window.is_playing)
        entered3, gate3 = service.block()
        window._reload_outfit_clip()
        self.wait(entered3.is_set)
        window.play()
        gate3.set()
        self.wait(lambda: not window._workers)
        self.assertTrue(window.is_playing)
        self.assertGreaterEqual(window.current_position_ms, position)

    def test_full_and_local_outfit_reload_preserve_pause_play_and_position(self):
        for local in (False, True):
            with self.subTest(local=local):
                service = PlaybackService()
                window = self.window(service)
                if local:
                    action = projects.duplicate_clip(service.clip(), projects.SourceClipRef("archer", "base", "skill"))
                    window._request_local_action(action, (1,))
                    self.wait(lambda: not window._workers)
                else:
                    window._loaded_action_id = "skill"
                window.seek_time(1460)
                window.play()
                entered1, gate1 = service.block()
                window._reload_outfit_clip()
                self.wait(entered1.is_set)
                self.assertTrue(window.is_playing)
                entered2, gate2 = service.block()
                window._reload_outfit_clip()
                self.wait(entered2.is_set)
                window.pause()
                position = window.current_position_ms
                old_label = window._clip.label
                gate2.set()
                self.wait(lambda: window._clip.label != old_label)
                self.assertFalse(window.is_playing)
                self.assertAlmostEqual(window.current_position_ms, position, delta=1.)
                gate1.set()
                self.wait(lambda: not window._workers)
                entered3, gate3 = service.block()
                window._reload_outfit_clip()
                self.wait(entered3.is_set)
                window.play()
                gate3.set()
                self.wait(lambda: not window._workers)
                self.assertTrue(window.is_playing)

    def test_loading_hud_and_source_actions_allow_cancellation_and_retry_keep_view(self):
        service = PlaybackService()
        window = self.window(service)
        window.resize(1366, 768)
        original = window._clip
        entered, gate = service.block()
        window._reload_outfit_clip()
        self.wait(entered.is_set)
        self.wait(lambda: "fixture" in window.loading_detail.text())
        self.assertFalse(window.loading_panel.isVisible())
        self.assertEqual(window.preview._loading_text, "讀取圖片…")
        window.show_source_dialog()
        self.assertTrue(window.loading_cancel.isVisible())
        self.assertEqual((window.loading_progress.minimum(), window.loading_progress.maximum()), (0, 0))
        self.assertIs(window._clip, original)
        self.assertTrue(window.preview.has_pixels)
        QTest.mouseClick(window.loading_cancel, Qt.MouseButton.LeftButton)
        gate.set()
        self.wait(lambda: not window._workers)
        self.assertIs(window._clip, original)
        self.assertIn("已取消", window.loading_label.text())
        self.assertTrue(window.loading_retry.isVisible())
        QTest.mouseClick(window.loading_retry, Qt.MouseButton.LeftButton)
        self.wait(lambda: not window._workers)
        self.assertIsNot(window._clip, original)
        self.assertTrue(window.is_playing)
        window.show_runtime_settings()
        window.show_loading_check.setChecked(False)
        window._apply_runtime_settings()
        self.assertEqual(window.preview._loading_text, "")
        self.assertFalse(window.settings.value("view/showLoadingInfo", True, bool))

    def test_worker_error_visible_and_current_outfit_playback_retained(self):
        class Failing(PlaybackService):
            def apply_recording_outfit(self, character_id, clip, outfit, progress=None):
                raise ValueError("fixture unreadable outfit")
        service = Failing()
        window = self.window(service)
        original = service.clip(sequence="client_replay")
        window.set_clip(original)
        window.play()
        window._reload_outfit_clip()
        self.wait(lambda: not window._workers)
        self.assertIs(window._clip, original)
        self.assertTrue(window.is_playing)
        self.assertTrue(window.preview.has_pixels)
        self.assertIn("fixture unreadable outfit", window.loading_label.text())
        window.show_source_dialog()
        self.assertTrue(window.loading_retry.isVisible())

    def test_shared_policy_is_read_from_service_and_only_dirty_fields_are_written(self):
        shared = {"budget_bytes": 5 * 1024 ** 3, "allow_multiple_instances": True,
                  "disk_cache_enabled": True, "disk_budget_bytes": 20 * 1024 ** 3, "tracked_processes": 2}
        class BudgetService(PlaybackService):
            def __init__(self):
                super().__init__()
                self.configurations = []
            def runtime_budget_status(self):
                return dict(shared)
            def configure_runtime_budget(self, total_bytes=None, **options):
                self.configurations.append((total_bytes, options))
                if total_bytes is not None:
                    shared["budget_bytes"] = total_bytes
                shared.update({key: value for key, value in options.items() if value is not None})
        service1, service2 = BudgetService(), BudgetService()
        first, second = self.window(service1), self.window(service2)
        second.settings.setValue("runtime/sharedRamGiB", 99.)
        second.settings.setValue("runtime/allowMultipleInstances", False)
        first.show_runtime_settings()
        second.show_runtime_settings()
        self.assertEqual(second.shared_ram_spin.value(), 5.)
        self.assertTrue(second.multiple_instances_check.isChecked())
        first.shared_ram_spin.setValue(3.5)
        first._apply_runtime_settings()
        second.multiple_instances_check.setChecked(False)
        second._apply_runtime_settings()
        self.assertEqual(shared["budget_bytes"], round(3.5 * 1024 ** 3))
        self.assertFalse(shared["allow_multiple_instances"])
        self.assertIsNone(service2.configurations[-1][0])
        self.assertIsNone(service2.configurations[-1][1]["disk_cache_enabled"])
        self.assertTrue(first.isVisible())
        self.assertTrue(second.isVisible())

    def test_disk_raster_pixels_alpha_camera_and_gui_cache_remain_bounded(self):
        image = Image.new("RGBA", (32, 32))
        image.paste((201, 43, 75, 255), (10, 4, 18, 28))
        output = BytesIO()
        image.save(output, format="PNG")
        class DiskReference:
            image_size = (32, 32)
            alpha_bounds = (10, 4, 18, 28)
            calls = 0
            def read_bytes(self):
                self.calls += 1
                return output.getvalue()
        ref = DiskReference()
        pixmap = _image_to_pixmap(ref)
        self.assertEqual(pixmap.toImage().pixelColor(11, 5).getRgb(), (201, 43, 75, 255))
        preview = PreviewWidget()
        preview.set_clip((Frame(100, 0, (Layer("body", ref, -16, -32, image_size=(32, 32)),)),), focus_character=True)
        self.assertEqual(preview.character_bounds.getRect(), (-6., -28., 8., 24.))
        self.assertEqual(ref.calls, 2)  # Direct conversion + current frame; bounds do no disk I/O.
        preview.set_cache_budget(0)
        self.assertEqual(preview._image_cache_bytes, 0)
        self.assertEqual(preview._tint_cache_bytes, 0)
        self.assertTrue(preview.has_pixels)
        preview.close()

    def test_disk_bound_summaries_do_not_decode_the_whole_clip_on_gui(self):
        output = BytesIO()
        pixels("red", (8, 12)).save(output, format="PNG")
        calls = []
        class DiskReference:
            image_size = (8, 12)
            alpha_bounds = (0, 0, 8, 12)
            def read_bytes(self):
                calls.append(self)
                return output.getvalue()
        sources = [DiskReference() for _ in range(100)]
        preview = PreviewWidget()
        preview.set_clip(tuple(Frame(100, index, (Layer("body", source, image_size=(8, 12)),))
                               for index, source in enumerate(sources)), focus_character=True)
        self.assertEqual(calls, [sources[0]])
        preview.set_frame(99)
        self.assertEqual(calls, [sources[0], sources[99]])
        preview.close()

    def test_disk_read_failure_is_reported_once_without_escaping_frame_preparation(self):
        class Unreadable:
            image_size = (16, 24)
            def read_bytes(self):
                raise OSError("fixture disk cache unavailable")
        source = Unreadable()
        preview = PreviewWidget()
        failures = []
        preview.imageReadError.connect(failures.append)
        frames = tuple(Frame(100, index, (Layer("body", source, image_size=(16, 24)),)) for index in range(2))
        preview.set_clip(frames)
        preview.set_frame(1)
        self.assertEqual(failures, ["fixture disk cache unavailable"])
        self.assertEqual(preview._prepared_frame, ())
        preview.close()


if __name__ == "__main__":
    unittest.main()
