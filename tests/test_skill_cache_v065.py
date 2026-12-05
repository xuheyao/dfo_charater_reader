"""Source identity, bounded retention, cooperative retries and shared-raster life."""
from __future__ import annotations

from dataclasses import replace
import gc
from io import BytesIO
import os
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch
import weakref

from tests import test_service as fixtures
from tests import test_skill_replay as replays
from tests.test_service_budget_v062 import signature
from dfo_reader import action_projects as projects
from dfo_reader.contracts import Clip, Frame, Job, Layer
from dfo_reader.resource_budget import DiskImageRef, ResourceBudget
from dfo_reader.service import ReaderError, ReaderService
from dfo_reader.skill_cache import SkillClipCache, clip_retained_bytes


class Raster:
    size = (4, 4)

    def close(self):
        raise AssertionError("retention must never force-close a shared raster")


def clip_with(image=None, *, samples=1):
    image = image if image is not None else Raster()
    return Clip("fixture", tuple(Frame(None, number, (Layer("body", image),),
                                      source_tick=number, preview_duration_ms=1) for number in range(samples)))


class SkillClipCacheTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.cache = SkillClipCache(clock=lambda: self.now, max_entries=3)

    def test_duplicate_canonical_keys_and_aliases_have_one_owner(self):
        first, second = clip_with(), clip_with()
        self.assertIs(self.cache.put("a", first, aliases=("default",)), first)
        before = self.cache.status()["retained_bytes_estimate"]
        self.assertIs(self.cache.put("a", second), first)
        self.assertIs(self.cache.get("default"), first)
        self.assertEqual(self.cache.status()["entries"], 1)
        self.assertEqual(self.cache.status()["retained_bytes_estimate"], before)

    def test_shared_images_and_recording_origin_are_not_counted_per_sample(self):
        shared = Raster()
        reused = clip_with(shared, samples=3)
        distinct = replace(reused, frames=tuple(replace(frame, layers=(Layer("body", Raster()),)) for frame in reused.frames))
        self.assertEqual(clip_retained_bytes(distinct) - clip_retained_bytes(reused), 2 * 4 * 4 * 4)
        derived = replace(reused)
        derived._recording_origin = reused
        self.assertEqual(clip_retained_bytes(derived), clip_retained_bytes(reused) + 512 + 3 * (192 + 256))

    def test_inactive_lru_reorders_on_revisit(self):
        for key in ("a", "b", "c"):
            self.cache.put(key, clip_with())
            self.now += 1
        self.cache.get("a")
        self.cache.put("d", clip_with())
        self.assertIsNone(self.cache.get("b"))
        self.assertIsNotNone(self.cache.get("a"))
        self.assertIsNotNone(self.cache.get("c"))

    def test_twenty_minute_expiry_is_monotonic_and_starts_when_unpinned(self):
        self.cache.put("active", clip_with())
        self.cache.put("idle", clip_with())
        self.cache.set_active_keys(("active",))
        self.now = 5000
        self.assertEqual(self.cache.expire(), 1)
        self.assertIsNotNone(self.cache.get("active"))
        self.cache.set_active_keys(())
        self.now += 1199.999
        self.assertEqual(self.cache.expire(), 0)
        self.now += .001
        self.assertEqual(self.cache.expire(), 1)

    def test_active_entries_are_exempt_from_lru_pressure_and_count_bound(self):
        self.cache = SkillClipCache(clock=lambda: self.now, max_entries=1)
        active = clip_with()
        self.cache.put("a", active)
        self.cache.set_active_keys(("a",))
        self.cache.put("b", clip_with())
        self.assertIs(self.cache.get("a"), active)
        self.assertIsNone(self.cache.get("b"))
        self.assertFalse(self.cache.evict_one())

    def test_large_inactive_entry_is_not_retained_beyond_byte_bound(self):
        self.cache = SkillClipCache(max_bytes=10)
        clip = clip_with()
        self.assertIs(self.cache.put("large", clip), clip)
        self.assertIsNone(self.cache.get("large"))
        self.assertEqual(self.cache.status()["retained_bytes_estimate"], 0)

    def test_lowered_byte_bound_keeps_active_clip_and_releases_it_after_leave(self):
        self.cache.put("a", clip_with())
        self.cache.set_active_keys(("a",))
        self.cache.set_max_bytes(10)
        self.assertIsNotNone(self.cache.get("a"))
        self.cache.set_active_keys(())
        self.assertIsNone(self.cache.get("a"))

    def test_eviction_releases_sole_owner_without_closing_local_shared_image(self):
        image = Raster()
        source = clip_with(image)
        local = replace(source, frames=(replace(source.frames[0]),))
        source_ref, raster_ref = weakref.ref(source), weakref.ref(image)
        self.cache.put("source", source)
        del source, image
        self.assertTrue(self.cache.evict_one())
        self.assertIsNone(source_ref())
        self.assertIs(local.frames[0].layers[0].image, raster_ref())
        del local
        self.assertIsNone(raster_ref())


class SkillBudgetRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = Path(self.temp.name) / "runtime"
        self.cache = SkillClipCache()
        self.private = 100
        def probe(pid):
            return {"alive": True, "start_id": "same-process", "private_bytes": self.private + self.cache.status()["entries"] * 60,
                    "working_set_bytes": 99, "measurement_kind": "fixture-private"}
        self.manager = ResourceBudget(self.runtime, process_probe=probe)
        self.addCleanup(self.manager.close)
        self.manager.configure(200)
        self.token = self.manager.add_memory_reclaimer(self.cache.evict_one)

    def test_admission_remeasures_and_retries_after_each_inactive_release(self):
        self.cache.put("older", clip_with())
        self.cache.put("newer", clip_with())
        reservation = self.manager.try_reserve(80, purpose="unrelated pose decode")
        self.assertIsNotNone(reservation)
        self.assertEqual(self.cache.status()["entries"], 0)
        self.assertEqual(self.cache.status()["evictions"]["pressure"], 2)
        reservation.close()
        self.assertEqual(self.manager.status()["reserved_bytes"], 0)

    def test_pinned_active_clip_survives_rejected_retry(self):
        active = clip_with()
        self.cache.put("active", active)
        self.cache.set_active_keys(("active",))
        self.cache.put("inactive", clip_with())
        self.assertIsNone(self.manager.try_reserve(80))
        self.assertIs(self.cache.get("active"), active)
        self.assertIsNone(self.cache.get("inactive"))
        self.assertEqual(self.manager.status()["reserved_bytes"], 0)

    def test_allocator_commit_not_falling_remains_conservatively_rejected(self):
        self.cache.put("inactive", clip_with())
        self.private = 180
        self.assertIsNone(self.manager.try_reserve(80))
        self.assertEqual(self.cache.status()["entries"], 0)
        self.assertEqual(self.manager.status()["reserved_bytes"], 0)

    def test_callback_reentry_is_guarded_and_runs_outside_database_transaction(self):
        self.manager.remove_memory_reclaimer(self.token)
        calls = []
        def reclaim():
            calls.append(self.manager.try_reserve(1000))
            # A second connection can write while this callback is running.
            with sqlite3.connect(self.runtime / "resources.sqlite3", timeout=.1) as db:
                db.execute("UPDATE policy SET revision=revision+1 WHERE id=1")
            db.close()
            return False
        self.manager.add_memory_reclaimer(reclaim)
        self.assertIsNone(self.manager.try_reserve(1000))
        self.assertEqual(calls, [None])

    def test_registration_is_weak_and_expired_drop_still_triggers_retry(self):
        self.manager.remove_memory_reclaimer(self.token)
        now = [0]
        cache = SkillClipCache(clock=lambda: now[0])
        cache.put("expired", clip_with())
        now[0] = 1200
        self.assertTrue(cache.evict_one())
        cache_ref = weakref.ref(cache)
        self.manager.add_memory_reclaimer(cache.evict_one)
        del cache
        self.assertIsNone(cache_ref())
        self.assertIsNone(self.manager.try_reserve(1000))


class ServiceSkillCacheTests(unittest.TestCase):
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    _public_replay = fixtures.ServiceTests._public_replay
    source = fixtures.ServiceTests.source

    def setUp(self):
        fixtures.ServiceTests.setUp(self)
        self.addCleanup(self.temp.cleanup)
        self.path = self._public_replay()
        self.write_recording()
        self.now = 0.0

    def write_recording(self, *, ticks=(10, 21), rotation=1., scale_y=0.):
        before = self.path.stat().st_mtime_ns
        payload = struct.pack("<4I5f3B", 0, 2, 0xFFFFFFFF, 0, rotation, 1., scale_y, 5., 8., 0, 0, 0)
        record = struct.pack("<II", 3, len(payload)) + payload
        self.path.write_bytes(replays.fixture(commands=[(0, record)], strings=(fixtures.IMG.encode(),),
            frames=[(tick, (0,), ((20 + number, 30),)) for number, tick in enumerate(ticks)], duration=ticks[-1]))
        # Windows can coalesce timestamps of immediate same-length writes.
        # Exercise the documented file-identity guard with an explicit change.
        os.utime(self.path, ns=(before + 1_000_000_000, before + 1_000_000_000))

    def reader(self, *, managed=False, headroom=16 * 1024 * 1024):
        manager = None
        if managed:
            def probe(pid):
                return {"alive": True, "start_id": "fixture", "private_bytes": 10 * 1024 * 1024,
                        "working_set_bytes": 11 * 1024 * 1024, "measurement_kind": "fixture-private"}
            manager = ResourceBudget(self.root / "runtime", process_probe=probe)
            manager.configure(10 * 1024 * 1024 + headroom)
            self.addCleanup(manager.close)
        cache = SkillClipCache(clock=lambda: self.now)
        reader = ReaderService(resource_budget=manager, skill_cache=cache)
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        return reader, character.id, character.jobs[0].id, "public-skill:Male Slayer:44", manager

    def test_repeated_default_and_explicit_variant_reuse_one_complete_clip(self):
        reader, character, job, action, _ = self.reader()
        with patch.object(reader, "_replay_clip", wraps=reader._replay_clip) as decode:
            first = reader.load_clip(character, job, action)
            second = reader.load_clip(character, job, action)
            explicit = reader.load_clip(character, job, first.selected_variant)
        self.assertIs(first, second)
        self.assertIs(first, explicit)
        self.assertEqual(decode.call_count, 1)
        self.assertEqual(reader._skill_cache.status()["entries"], 1)
        self.assertIs(reader.get_cached_skill_clip(reader.skill_clip_cache_key(character, job, action)), first)
        self.assertEqual(first._skill_cache_key, reader.skill_clip_cache_key(character, job, first.selected_variant))
        self.assertEqual([frame.source_tick for frame in first.frames], [10, 21])
        self.assertTrue(all(frame.duration_ms is None for frame in first.frames))

    def test_direct_client_recording_variant_keeps_its_own_identity(self):
        reader, character, _, _, _ = self.reader()
        job = character + "#recordings"
        selected_job = next(row for row in reader._state.characters[character].jobs if row.id == job)
        action = next(action for action in selected_job.actions if action.id.startswith("client-recording:"))
        first = reader.load_clip(character, job, action.id)
        self.assertIs(reader.load_clip(character, job, action.id), first)
        self.assertEqual(first._skill_cache_key, reader.skill_clip_cache_key(character, job, action.id))

    def test_unresolvable_selected_variant_falls_back_to_legal_request_identity(self):
        reader, character, job, action, _ = self.reader()
        result = replace(clip_with(), selected_variant="unknown-variant")
        with patch.object(reader, "_public_skill_clip", return_value=result):
            first = reader.load_clip(character, job, action)
        self.assertIsNotNone(first._skill_cache_key)
        self.assertNotIn(None, reader._skill_cache._entries)
        self.assertIs(reader.load_clip(character, job, action), first)

    def test_empty_unsupported_result_is_not_retained_as_loaded_pixels(self):
        reader, character, job, action, _ = self.reader()
        empty = Clip("unavailable", (), selected_variant="unknown-variant")
        with patch.object(reader, "_public_skill_clip", return_value=empty):
            self.assertIs(reader.load_clip(character, job, action), empty)
        self.assertEqual(reader._skill_cache.status()["entries"], 0)

    def test_cancellation_at_completed_worker_handoff_does_not_retain_unviewed_clip(self):
        reader, character, job, action, _ = self.reader()
        def cancel(message):
            if message.startswith("載入完成"):
                raise RuntimeError("cancelled before handoff")
        with self.assertRaisesRegex(RuntimeError, "before handoff"):
            reader.load_clip(character, job, action, cancel)
        self.assertEqual(reader._skill_cache.status()["entries"], 0)

    def test_script_skill_cache_preserves_native_delays_and_invalidates_changed_ani(self):
        reader = ReaderService()
        self.addCleanup(reader.close)
        scripts = self.source()
        reader.set_scripts_root(scripts)
        character = reader.scan(self.root).characters[0]
        job = character.jobs[0]
        action = next(action for action in job.actions if action.label == "來源技能")
        first = reader.load_clip(character.id, job.id, action.id)
        self.assertEqual([frame.duration_ms for frame in first.frames], [40, 160])
        self.assertIs(reader.load_clip(character.id, job.id, first.selected_variant), first)
        ani = scripts / "character/swordman/animation/stand.ani"
        ani.write_text(ani.read_text(encoding="utf-8").replace("[DELAY] 40", "[DELAY] 41"), encoding="utf-8")
        second = reader.load_clip(character.id, job.id, action.id)
        self.assertNotEqual(second._skill_cache_key, first._skill_cache_key)
        self.assertEqual([frame.duration_ms for frame in second.frames], [41, 160])
        self.assertEqual([frame.duration_ms for frame in first.frames], [40, 160])

    def test_shared_policy_updates_retained_byte_bound_on_configure_and_timer(self):
        reader, _, _, _, manager = self.reader(managed=True)
        self.assertEqual(reader.maintain_skill_cache()["max_retained_bytes"], manager.read_policy()["budget_bytes"])
        reader.configure_runtime_budget(20 * 1024 * 1024)
        self.assertEqual(reader._skill_cache.status()["max_retained_bytes"], 20 * 1024 * 1024)
        manager.configure(30 * 1024 * 1024)  # Another registered view may configure the shared policy.
        self.assertEqual(reader.maintain_skill_cache()["max_retained_bytes"], 30 * 1024 * 1024)

    def test_npk_source_change_invalidates_old_key_and_refreshes_archive_index(self):
        reader, character, job, action, _ = self.reader()
        first = reader.load_clip(character, job, action)
        old_key, old_signature = first._skill_cache_key, signature(first)
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image(colors=((5, 6, 7, 255),) * 3, size=(2, 1)))])
        self.assertIsNone(reader.get_cached_skill_clip(old_key))
        second = reader.load_clip(character, job, action)
        self.assertNotEqual(second._skill_cache_key, old_key)
        self.assertNotEqual(signature(second), old_signature)
        self.assertEqual(signature(first), old_signature)

    def test_replay_change_invalidates_timing_identity_without_rewriting_old_samples(self):
        reader, character, job, action, _ = self.reader()
        first = reader.load_clip(character, job, action)
        self.write_recording(ticks=(12, 42))
        second = reader.load_clip(character, job, action)
        self.assertIsNot(first, second)
        self.assertEqual([frame.source_tick for frame in first.frames], [10, 21])
        self.assertEqual([frame.source_tick for frame in second.frames], [12, 42])
        self.assertEqual([frame.preview_duration_ms for frame in second.frames], [30, 0])
        self.assertTrue(all(frame.duration_ms is None for frame in second.frames))

    def test_actual_source_change_revalidates_a_supplied_live_local_source(self):
        reader, character, job, action, _ = self.reader()
        source = reader.load_clip(character, job, action)
        before = signature(source)
        copied = projects.duplicate_character_clip(source, projects.SourceClipRef(character, job, action))
        definition = projects.local_action_to_definition(copied)
        with patch.object(reader, "_read_replay", side_effect=AssertionError("unchanged live source must reuse its decoded samples")):
            same = reader.build_custom_clip(character, definition, source_clip=source)
        self.assertEqual([frame.source_tick for frame in same.frames], [10, 21])
        self.write_recording(ticks=(11, 21))
        with self.assertRaisesRegex(ReaderError, "已改變"):
            reader.build_custom_clip(character, definition, source_clip=source)
        self.assertEqual(signature(source), before)

    def test_actual_ambiguous_actor_source_change_invalidates_cached_pose_identity(self):
        self.write_recording(rotation=0., scale_y=1.)
        reader, character, job, action, _ = self.reader()
        source = reader.load_clip(character, job, action)
        self.assertEqual(source.frames[0].image_index, 2)
        self.assertTrue(source.frames[0].body_sheet_id)
        payload = struct.pack("<4I5f3B", 0, 2, 0xFFFFFFFF, 0, 0., 1., 1., 5., 8., 0, 0, 0)
        record = struct.pack("<II", 3, len(payload)) + payload
        self.path.write_bytes(replays.fixture(commands=[(0, record)], strings=(fixtures.IMG.encode(),),
            frames=[(10, (0, 0), ((20, 30), (80, 30))), (21, (0,), ((21, 30),))], duration=21))
        ambiguous = reader.load_clip(character, job, action)
        self.assertNotEqual(ambiguous._skill_cache_key, source._skill_cache_key)
        self.assertIsNone(ambiguous.frames[0].image_index)
        self.assertEqual(ambiguous.frames[0].body_sheet_id, "")
        self.assertEqual(source.frames[0].image_index, 2)

    def test_actual_npk_change_revalidates_supplied_live_local_rasters(self):
        reader, character, job, action, _ = self.reader()
        source = reader.load_clip(character, job, action)
        before = signature(source)
        copied = projects.duplicate_character_clip(source, projects.SourceClipRef(character, job, action))
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image(colors=((1, 2, 3, 255),) * 3, size=(2, 1)))])
        local = reader.build_custom_clip(character, projects.local_action_to_definition(copied), source_clip=source)
        self.assertEqual([frame.source_tick for frame in local.frames], [10, 21])
        self.assertEqual(local.frames[0].layers[0].image.size, (2, 1))
        self.assertEqual(source.frames[0].layers[0].image.size, (1, 1))
        self.assertEqual(signature(source), before)

    def test_rescan_clears_retention_without_damaging_still_displayed_clip(self):
        reader, character, job, action, _ = self.reader()
        first = reader.load_clip(character, job, action)
        before = signature(first)
        reader.set_active_skill_clips((first,))
        reader.scan(self.root)
        self.assertEqual(reader._skill_cache.status()["entries"], 0)
        self.assertIsNone(reader.get_cached_skill_clip(first._skill_cache_key))
        self.assertEqual(signature(first), before)

    def test_active_clip_survives_idle_expiry_then_expires_twenty_minutes_after_leave(self):
        reader, character, job, action, _ = self.reader()
        clip = reader.load_clip(character, job, action)
        reader.set_active_skill_clips((clip,))
        self.now = 3600
        self.assertEqual(reader.maintain_skill_cache()["entries"], 1)
        reader.set_active_skill_clips(())
        self.now += 1200
        self.assertEqual(reader.maintain_skill_cache()["entries"], 0)
        self.assertEqual(len(clip.frames), 2)

    def test_explicit_local_outfit_uses_separate_cache_identity_and_preserves_source(self):
        reader, character, job, action, _ = self.reader()
        source = reader.load_clip(character, job, action)
        before, source_key = signature(source), source._skill_cache_key
        outfit = reader.wardrobe(character).default_outfit
        derived = reader.load_clip(character, job, action, outfit=outfit)
        self.assertIsNot(source, derived)
        self.assertNotEqual(derived._skill_cache_key, source_key)
        self.assertEqual(source._skill_cache_key, source_key)
        self.assertEqual(signature(source), before)
        self.assertTrue(any(layer.kind == "clothes" for frame in derived.frames for layer in frame.layers))
        self.assertIs(reader.load_clip(character, job, action), source)
        self.assertIs(reader.load_clip(character, job, action, outfit=outfit), derived)

    def test_disk_png_pins_survive_retention_expiry_and_release_after_last_local_reference(self):
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image(size=(64, 64)))])
        reader, character, job, action, manager = self.reader(managed=True)
        original = reader._read_replay
        def lower_after_parse(*args, **kwargs):
            replay = original(*args, **kwargs)
            manager.configure(10 * 1024 * 1024 + 300 * 1024)
            return replay
        with patch.object(reader, "_read_replay", side_effect=lower_after_parse):
            selected = reader._skill_options(reader._state, reader._state.routes[action])[0][0].id
            source = reader.load_clip(character, job, selected)
        self.assertIsInstance(source.frames[0].layers[0].image, DiskImageRef)
        local = replace(source, frames=(replace(source.frames[0]),))
        before = signature(local)
        del source
        self.now = 1200
        reader.maintain_skill_cache()
        self.assertEqual(reader._skill_cache.status()["entries"], 0)
        manager.configure(disk_budget_bytes=1)
        self.assertEqual(signature(local), before)
        self.assertGreater(manager.status()["disk_pinned_bytes"], 0)
        del local
        gc.collect()
        manager.configure(disk_budget_bytes=1)
        self.assertEqual(manager.status()["disk_files"], 0)
        self.assertEqual(manager.status()["reserved_bytes"], 0)

    def test_local_character_copy_retains_sample_mapping_and_cache_pin_metadata(self):
        reader, character, job, action, _ = self.reader()
        source = reader.load_clip(character, job, action)
        reference = projects.SourceClipRef(character, job, action)
        copied = projects.duplicate_character_clip(source, reference)
        local = reader.build_custom_clip(character, projects.local_action_to_definition(copied), source_clip=source)
        self.assertIn(source._skill_cache_key, local._skill_source_cache_keys)
        reader.set_active_skill_clips((local,))
        self.now = 5000
        self.assertEqual(reader.maintain_skill_cache()["active_entries"], 1)
        self.assertEqual([frame.source_tick for frame in local.frames], [10, 21])
        self.assertTrue(all(layer.kind in ("body", "clothes") for frame in local.frames for layer in frame.layers))

    def test_cancelled_cache_hit_never_creates_an_active_pin(self):
        reader, character, job, action, _ = self.reader()
        reader.load_clip(character, job, action)
        def cancel(message):
            raise RuntimeError("cancelled stale worker")
        with self.assertRaisesRegex(RuntimeError, "stale worker"):
            reader.load_clip(character, job, action, cancel)
        self.assertEqual(reader._skill_cache.status()["active_entries"], 0)
        self.now = 1200
        self.assertEqual(reader.maintain_skill_cache()["entries"], 0)

    def test_skills_cache_never_bypasses_cross_character_job_validation(self):
        reader, character, job, action, _ = self.reader()
        reader.load_clip(character, job, action)
        with self.assertRaisesRegex(ReaderError, "職業"):
            reader.load_clip(character, "foreign-job", action)
        with self.assertRaisesRegex(ReaderError, "角色"):
            reader.load_clip("foreign-character", job, action)

    def test_job_outfit_discovery_is_lazy_reused_and_bound_to_actual_sources(self):
        reader, character, _, _, _ = self.reader()
        job = next(job for job in reader._state.characters[character].jobs if job.label == "Test job")
        with patch.object(reader, "_read_replay", wraps=reader._read_replay) as parse:
            options = reader.job_outfit_options(character, job.id)
            default = reader.job_default_outfit(character, job.id)
            self.assertEqual(parse.call_count, 1)
            self.assertTrue(default.available)
            self.assertFalse(default.verified_official)
            self.assertIn(default.id, {row.id for row in options})
            self.write_recording(ticks=(20, 42))
            reader.job_default_outfit(character, job.id)
            self.assertEqual(parse.call_count, 2)
            self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image(size=(2, 1)))])
            reader.job_default_outfit(character, job.id)
            self.assertEqual(parse.call_count, 3)
        metadata = reader._state.public_catalog.skill_path
        metadata.write_text(metadata.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ReaderError, "來源目錄已改變"):
            reader.job_default_outfit(character, job.id)

    def test_virtual_job_default_reuses_explicit_parent_reference(self):
        reader, character, _, _, _ = self.reader()
        source_character = reader._state.characters[character]
        job = next(job for job in source_character.jobs if job.label == "Test job")
        virtual = Job("fixture-virtual", "fixture transformed", parent_job_id=job.id, variant_kind="recorded")
        reader._state.characters[character] = replace(source_character, jobs=(*source_character.jobs, virtual))
        with patch.object(reader, "_read_replay", wraps=reader._read_replay) as parse:
            default = reader.job_default_outfit(character, virtual.id)
            parent_default = reader.job_default_outfit(character, job.id)
        self.assertEqual(parse.call_count, 1)
        self.assertEqual(default.job_id, virtual.id)
        self.assertEqual(default.outfit, parent_default.outfit)
        self.assertTrue(default.available)


if __name__ == "__main__":
    unittest.main()
