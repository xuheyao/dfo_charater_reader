"""Managed admission before allocation, disk parity and released reservations."""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
import os
import struct
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image
from tests import test_service as fixtures
from tests import test_skill_replay as replay_fixtures
from dfo_reader.image_decode import ImgImage
from dfo_reader.replay_allocation import replay_allocation_estimate
from dfo_reader.resource_budget import DiskImageRef, ResourceBudget
from dfo_reader.service import ReaderError, ReaderService
from dfo_reader.skill_replay import ReplayFormatError, load_replay
from dfo_reader import action_projects as projects


BASE = 10 * 1024 * 1024


def probe(pid):
    return {"alive": pid == os.getpid(), "start_id": "fixture-start", "private_bytes": BASE,
            "working_set_bytes": BASE, "measurement_kind": "fixture-private"}


def signature(clip):
    rows = []
    for frame in clip.frames:
        layers = []
        for layer in frame.layers:
            if isinstance(layer.image, DiskImageRef):
                with Image.open(BytesIO(layer.image.read_bytes())) as encoded:
                    pixels = encoded.convert("RGBA")
            elif isinstance(layer.image, bytes):
                with Image.open(BytesIO(layer.image)) as encoded:
                    pixels = encoded.convert("RGBA")
            else:
                pixels = layer.image
            layers.append((layer.name, layer.kind, layer.x, layer.y, layer.source, pixels.size,
                sha256(pixels.tobytes()).hexdigest(), asdict(layer.render_transform) if layer.render_transform else None,
                layer.preview_composition, layer.preview_geometry))
        rows.append((frame.source_index, frame.image_index, frame.duration_ms, frame.source_tick,
                     frame.preview_duration_ms, frame.body_sheet_id, tuple(layers)))
    return clip.sequence_source, clip.timing_source, clip.duration_ms, tuple(rows)


class ServiceBudgetTests(unittest.TestCase):
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    _public_replay = fixtures.ServiceTests._public_replay
    _mock_replay = fixtures.ServiceTests._mock_replay

    def setUp(self):
        fixtures.ServiceTests.setUp(self)
        self.addCleanup(self.temp.cleanup)

    def budget(self, headroom=300 * 1024):
        manager = ResourceBudget(self.root / "runtime-cache", process_probe=probe)
        manager.configure(BASE + headroom)
        self.addCleanup(manager.close)
        return manager

    def sheet(self, *, manager=None):
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image(size=(64, 64)))])
        reader = ReaderService(resource_budget=manager)
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        return reader, character, character.jobs[0].actions[0].id

    def test_ordinary_clip_spills_early_and_keeps_all_pixels_samples_and_coordinates(self):
        plain, character, action = self.sheet()
        baseline = plain.load_clip(character.id, character.jobs[0].id, action)
        manager = self.budget()
        managed, current, action = self.sheet(manager=manager)
        original = ImgImage.get_frame
        observed = []
        def decoded(image, index, *args, **kwargs):
            observed.append(manager.status()["reserved_bytes"])
            self.assertGreater(observed[-1], 0, "reserve must precede source pixel decoding")
            return original(image, index, *args, **kwargs)
        with patch.object(ImgImage, "get_frame", decoded):
            spilled = managed.load_clip(current.id, current.jobs[0].id, action)
        self.assertEqual(signature(spilled), signature(baseline))
        self.assertEqual(len(spilled.frames), 3)
        self.assertTrue(all(isinstance(frame.layers[0].image, DiskImageRef) for frame in spilled.frames))
        self.assertTrue(all(frame.layers[0].image.alpha_bounds == (0, 0, 64, 64) for frame in spilled.frames))
        self.assertTrue(observed)
        self.assertEqual(manager.status()["reserved_bytes"], 0)
        self.assertEqual(manager.status()["disk_files"], 3)
        self.assertFalse(manager.status()["hard_os_ram_cap"])
        composed = managed._composite_thumbnail_layers(spilled.frames[0].layers)
        self.assertEqual(composed.size, (64, 64))

    def test_disabled_disk_cache_refuses_before_any_pixel_decode(self):
        manager = self.budget()
        manager.configure(disk_cache_enabled=False)
        reader, character, action = self.sheet(manager=manager)
        with patch.object(ImgImage, "get_frame", side_effect=AssertionError("must reserve first")):
            with self.assertRaisesRegex(ReaderError, "磁碟快取未啟用"):
                reader.load_clip(character.id, character.jobs[0].id, action)
        self.assertEqual(manager.status()["reserved_bytes"], 0)
        self.assertEqual(manager.status()["disk_files"], 0)

    def test_low_single_decode_headroom_refuses_and_releases_every_reservation(self):
        manager = self.budget(headroom=1)
        reader, character, action = self.sheet(manager=manager)
        with patch.object(ImgImage, "get_frame", side_effect=AssertionError("single decode must be admitted")):
            with self.assertRaisesRegex(ReaderError, "單張貼圖"):
                reader.load_clip(character.id, character.jobs[0].id, action)
        self.assertEqual(manager.status()["reserved_bytes"], 0)

    def test_cancel_during_admitted_raw_load_releases_reservation(self):
        manager = self.budget(headroom=8 * 1024 * 1024)
        reader, character, action = self.sheet(manager=manager)
        def cancel(message):
            if message.startswith("讀取圖片"):
                self.assertGreater(manager.status()["reserved_bytes"], 0)
                raise RuntimeError("fixture cancel")
        with self.assertRaisesRegex(RuntimeError, "fixture cancel"):
            reader.load_clip(character.id, character.jobs[0].id, action, cancel)
        self.assertEqual(manager.status()["reserved_bytes"], 0)

    def test_cancel_during_disk_stage_does_not_leak_reservation_or_change_live_clip(self):
        manager = self.budget()
        reader, character, action = self.sheet(manager=manager)
        first = reader.load_clip(character.id, character.jobs[0].id, action)
        before = signature(first)
        original = reader._disk_pixels
        def cancel(pixels):
            result = original(pixels)
            self.assertGreater(manager.status()["reserved_bytes"], 0)
            raise RuntimeError("fixture stage cancel")
        with patch.object(reader, "_disk_pixels", side_effect=cancel):
            with self.assertRaisesRegex(RuntimeError, "fixture stage cancel"):
                reader.load_clip(character.id, character.jobs[0].id, action)
        self.assertEqual(manager.status()["reserved_bytes"], 0)
        self.assertEqual(signature(first), before)

    def test_live_disk_handles_survive_tighter_cache_policy_and_rejected_new_load(self):
        manager = self.budget()
        reader, character, action = self.sheet(manager=manager)
        first = reader.load_clip(character.id, character.jobs[0].id, action)
        before = signature(first)
        manager.configure(disk_budget_bytes=1)
        # A new source color needs a new blob; all prior frames are pinned.
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image(size=(64, 64),
            colors=((1, 2, 3, 255), (2, 3, 4, 255), (3, 4, 5, 255))))])
        reader.scan(self.root)
        with self.assertRaisesRegex(ReaderError, "快取"):
            reader.load_clip(character.id, character.jobs[0].id, action)
        self.assertEqual(signature(first), before)
        self.assertTrue(manager.status()["disk_over_budget"])
        self.assertEqual(manager.status()["reserved_bytes"], 0)

    def test_status_and_configure_update_only_explicit_shared_fields(self):
        manager = self.budget(headroom=8 * 1024 * 1024)
        reader = ReaderService(resource_budget=manager)
        self.addCleanup(reader.close)
        manager.configure(allow_multiple_instances=False, disk_cache_enabled=False)
        reader.configure_runtime_budget(BASE + 9 * 1024 * 1024)
        state = reader.runtime_budget_status()
        self.assertEqual(state["budget_bytes"], BASE + 9 * 1024 * 1024)
        self.assertFalse(state["allow_multiple_instances"])
        self.assertFalse(state["disk_cache_enabled"])
        reader.scan(self.root)
        self.assertEqual(manager.status()["tracked_processes"], 1, "source scan must not close a live manager")

    def replay_pair(self):
        path = self._public_replay()
        payload = struct.pack("<4I5f3B", 0, 2, 0xFFFFFFFF, 0, 1., 1., 0., 5., 8., 0, 0, 0)
        record = struct.pack("<II", 3, len(payload)) + payload
        path.write_bytes(replay_fixtures.fixture(commands=[(0, record)], strings=(fixtures.IMG.encode(),),
            frames=[(10, (0,), ((20, 30),)), (21, (0,), ((21, 30),))], duration=21))
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image(size=(64, 64)))])
        for part in ("coat", "pants", "shoes", "hair"):
            self.write_pack(fixtures.SKIN.replace("skin.npk", part + ".npk"),
                [(fixtures.IMG.replace("/skin/", "/" + part + "/").replace("body0000", part + "0000a"), fixtures.image(x=6, size=(64, 64)))])
        plain = ReaderService()
        self.addCleanup(plain.close)
        character = plain.scan(self.root).characters[0]
        action = "public-skill:Male Slayer:44"
        choice = plain._skill_options(plain._state, plain._state.routes[action])[0][0].id
        baseline = plain.load_clip(character.id, character.jobs[0].id, choice)
        manager = self.budget(headroom=16 * 1024 * 1024)
        managed = ReaderService(resource_budget=manager)
        self.addCleanup(managed.close)
        current = managed.scan(self.root).characters[0]
        original = managed._read_replay
        def lower_after_parse(*args, **kwargs):
            replay = original(*args, **kwargs)
            manager.configure(BASE + 300 * 1024)
            return replay
        with patch.object(managed, "_read_replay", side_effect=lower_after_parse):
            spilled = managed.load_clip(current.id, current.jobs[0].id, choice)
        return plain, managed, manager, character, baseline, spilled, path

    def test_replay_disk_path_keeps_ticks_pivots_pixels_and_all_source_draws(self):
        plain, managed, manager, character, baseline, spilled, path = self.replay_pair()
        self.assertEqual(signature(spilled), signature(baseline))
        self.assertTrue(all(isinstance(frame.layers[0].image, DiskImageRef) for frame in spilled.frames))
        self.assertIs(spilled.frames[0].layers[0].image, spilled.frames[1].layers[0].image)
        self.assertEqual([frame.source_tick for frame in spilled.frames], [10, 21])
        self.assertEqual([frame.preview_duration_ms for frame in spilled.frames], [11, 0])
        self.assertTrue(all(frame.duration_ms is None for frame in spilled.frames))
        self.assertEqual(manager.status()["reserved_bytes"], 0)
        reference = projects.SourceClipRef(character.id, character.jobs[0].id, "public-skill:Male Slayer:44")
        copied = projects.duplicate_character_clip(spilled, reference)
        managed.max_clip_bytes = 1
        local = managed.build_custom_clip(character.id, projects.local_action_to_definition(copied), source_clip=spilled)
        self.assertEqual([frame.source_tick for frame in local.frames], [10, 21])
        self.assertTrue(all(frame.layers[0].image is spilled.frames[0].layers[0].image for frame in local.frames))

    def test_overlay_disk_crops_match_raw_overlay_and_keep_recorded_origin(self):
        plain, managed, manager, character, baseline, spilled, path = self.replay_pair()
        original = signature(spilled)
        raw_overlay = plain.apply_recording_outfit(character.id, baseline, None)
        disk_overlay = managed.apply_recording_outfit(character.id, spilled, None)
        self.assertEqual(signature(disk_overlay), signature(raw_overlay))
        self.assertTrue(any(isinstance(layer.image, DiskImageRef) for frame in disk_overlay.frames for layer in frame.layers if layer.kind == "clothes"))
        self.assertIs(disk_overlay._recording_origin, spilled)
        self.assertEqual(signature(spilled), original)
        self.assertEqual(manager.status()["reserved_bytes"], 0)

    def test_managed_replay_preflight_counts_real_blocks_and_preserves_parser_output(self):
        path = self.root / "minimal.rep"
        raw = replay_fixtures.fixture()
        path.write_bytes(raw)
        counts = replay_allocation_estimate(path)
        self.assertEqual((counts["frames"], counts["draws"], counts["input_bytes"]), (2, 3, len(raw)))
        manager = self.budget(headroom=16 * 1024 * 1024)
        reader = ReaderService(resource_budget=manager)
        self.addCleanup(reader.close)
        self.assertEqual(reader._read_replay(path), load_replay(path))
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(manager.status()["reserved_bytes"], 0)

    def test_streaming_preflight_keeps_counts_across_many_bounded_output_chunks(self):
        path = self.root / "chunked.rep"
        frames = [(number, (0,), ((1, 2),)) for number in range(5000)]
        for version in (1.4, 1.7):
            with self.subTest(version=version):
                path.write_bytes(replay_fixtures.fixture(commands=[(0, replay_fixtures.image_record())],
                    strings=(b"sprite/source.img",), frames=frames, version=version, duration=5000))
                counts = replay_allocation_estimate(path)
                self.assertEqual((counts["frames"], counts["draws"]), (5000, 5000))
                self.assertGreater(counts["decoded_bytes"], 64 * 1024)
                parsed = load_replay(path)
                self.assertEqual((len(parsed.frames), sum(len(frame.layers) for frame in parsed.frames)), (5000, 5000))

    def test_streaming_preflight_rejects_truncated_frame_boundary(self):
        path = self.root / "truncated.rep"
        path.write_bytes(replay_fixtures.fixture(sequence_suffix=b"\0"))
        with self.assertRaisesRegex(ReplayFormatError, "truncated"):
            replay_allocation_estimate(path)

    def test_replay_parser_is_not_called_when_preflight_or_parser_admission_is_denied(self):
        path = self.root / "minimal.rep"
        path.write_bytes(replay_fixtures.fixture())
        manager = self.budget(headroom=1)
        reader = ReaderService(resource_budget=manager)
        self.addCleanup(reader.close)
        with patch("dfo_reader.skill_replay.load_replay", side_effect=AssertionError("parser must wait")):
            with self.assertRaisesRegex(ReaderError, "尚未讀入"):
                reader._read_replay(path)
        manager.configure(BASE + 4 * 1024 * 1024)
        with patch("dfo_reader.skill_replay.load_replay", side_effect=AssertionError("parser must wait")):
            with self.assertRaisesRegex(ReaderError, "未執行新錄製解析"):
                reader._read_replay(path)
        self.assertEqual(manager.status()["reserved_bytes"], 0)

    def test_unsupported_or_cancelled_preflight_releases_reservation(self):
        path = self.root / "minimal.rep"
        path.write_bytes(replay_fixtures.fixture())
        manager = self.budget(headroom=16 * 1024 * 1024)
        reader = ReaderService(resource_budget=manager)
        self.addCleanup(reader.close)
        def cancel(message):
            self.assertGreater(manager.status()["reserved_bytes"], 0)
            raise RuntimeError("fixture preflight cancel")
        with self.assertRaisesRegex(RuntimeError, "preflight cancel"):
            reader._read_replay(path, cancel)
        path.write_bytes(b"unsupported container" * 3)
        with self.assertRaises(ReplayFormatError):
            reader._read_replay(path)
        self.assertEqual(manager.status()["reserved_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
