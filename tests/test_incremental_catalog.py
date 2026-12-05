"""Incremental source opening, atomic cancellation and per-character coalescing."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from dfo_reader.public_catalog import PublicCatalog
from dfo_reader.service import ReaderError, ReaderService


class IncrementalCatalogTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    source = fixtures.ServiceTests.source

    def public_source(self):
        self.setup_body()
        data = self.packs / "数据列表"
        data.mkdir()
        rows = [{"pageid": page, "title": "Skill " + owner, "type": "Active", "removed": False,
                 "owners": [{"base": owner, "name": owner, "family": family}]}
                for page, owner, family in ((1, "Male Slayer", "swordman"), (2, "Archer", "archer"))]
        (data / "公开技能目录.json").write_text(json.dumps(rows), encoding="utf-8")
        self.write_pack("sprite_character_archer_equipment_avatar_skin.npk", [])
        self.reader = ReaderService()
        self.addCleanup(self.reader.close)
        return self.reader

    def test_light_catalog_opens_no_archives_or_other_character_skill_routes(self):
        reader = self.public_source()
        with patch("dfo_reader.service.NpkArchive", side_effect=AssertionError("no IMG index yet")), \
             patch.object(PublicCatalog, "skills", side_effect=AssertionError("no character skills yet")), \
             patch.object(PublicCatalog, "resource_candidates", side_effect=AssertionError("no relation database yet")):
            snapshot = reader.open_source(self.root)
        self.assertEqual({row.id for row in snapshot.characters}, {"public:Male Slayer", "public:Archer"})
        self.assertTrue(all(not row.loaded and not row.jobs for row in snapshot.characters))
        self.assertEqual(snapshot.loaded_character_ids, ())
        self.assertEqual(reader._state.routes, {})
        self.assertEqual(len(snapshot.source_key), 64)

    def test_on_demand_and_repeated_selection_reuse_catalog_and_never_rescan(self):
        reader = self.public_source()
        reader.open_source(self.root)
        public = reader._state.public_catalog
        with patch.object(PublicCatalog, "skills", wraps=public.skills) as skills, \
             patch("dfo_reader.service.os.scandir", side_effect=AssertionError("do not rescan source")):
            first = reader.ensure_character("public:Male Slayer")
            calls = skills.call_count
            self.assertIs(reader.ensure_character(first.id), first)
            self.assertEqual(skills.call_count, calls)
            self.assertTrue(all(call.args[0].key == "Male Slayer" for call in skills.call_args_list))
        self.assertFalse(reader.character_ready("public:Archer"))
        self.assertTrue(reader.character_ready(first.id))
        second = reader.ensure_character("public:Archer")
        self.assertTrue(second.loaded)
        self.assertIs(reader._state.public_catalog, public)
        self.assertEqual(set(reader.current_catalog().loaded_character_ids), {first.id, second.id})

    def test_cancel_at_final_boundary_leaves_no_partial_routes_and_can_retry(self):
        reader = self.public_source()
        reader.open_source(self.root)
        def cancel(message):
            if message.startswith("角色索引已就緒"):
                raise RuntimeError("cancelled")
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            reader.ensure_character("public:Male Slayer", cancel)
        self.assertFalse(reader.character_ready("public:Male Slayer"))
        self.assertEqual(reader._state.routes, {})
        self.assertEqual(reader._state.actions_by_job, {})
        self.assertTrue(reader.ensure_character("public:Male Slayer").loaded)
        self.assertFalse(reader.character_ready("public:Archer"))

    def test_same_character_background_and_foreground_coalesce(self):
        reader = self.public_source()
        reader.open_source(self.root)
        entered, release = Event(), Event()
        original = reader._image_actions
        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("test loader not released")
            return original(*args, **kwargs)
        with patch.object(reader, "_image_actions", side_effect=blocked) as build, ThreadPoolExecutor(2) as pool:
            first = pool.submit(reader.ensure_character, "public:Male Slayer")
            self.assertTrue(entered.wait(5))
            second = pool.submit(reader.ensure_character, "public:Male Slayer")
            release.set()
            self.assertIs(first.result(5), second.result(5))
            self.assertEqual(build.call_count, 1)

    def test_source_switch_before_commit_never_publishes_old_routes(self):
        reader = self.public_source()
        reader.open_source(self.root)
        other = self.root / "other"
        (other / "ImagePacks2").mkdir(parents=True)
        def switch(message):
            if message.startswith("角色索引已就緒"):
                reader.open_source(other)
        with self.assertRaises(ReaderError):
            reader.ensure_character("public:Male Slayer", switch)
        self.assertEqual(Path(reader.current_catalog().root), other)
        self.assertEqual(reader._state.routes, {})

    def test_cancel_new_source_open_keeps_the_previous_source_intact(self):
        reader = self.public_source()
        reader.open_source(self.root)
        loaded = reader.ensure_character("public:Male Slayer")
        previous_state = reader._state
        other = self.root / "other"
        (other / "ImagePacks2").mkdir(parents=True)
        def cancel(message):
            if message.startswith("角色清單已就緒"):
                raise RuntimeError("cancelled source open")
        with self.assertRaisesRegex(RuntimeError, "cancelled source open"):
            reader.open_source(other, cancel)
        self.assertIs(reader._state, previous_state)
        self.assertIs(reader.ensure_character(loaded.id), loaded)

    def test_extracted_script_catalog_remains_incremental_and_compat_scan_matches(self):
        self.setup_body()
        reader = ReaderService()
        self.addCleanup(reader.close)
        reader.set_scripts_root(self.source())
        opened = reader.open_source(self.root)
        self.assertTrue(all(not row.loaded for row in opened.characters))
        first = reader.ensure_character(opened.characters[0].id)
        self.assertTrue(any(action.kind == "來源技能" for job in first.jobs for action in job.actions))
        loaded = reader.scan(self.root)
        self.assertEqual(loaded.characters[0], first)

    def test_cached_relation_lookup_does_not_repeat_remote_database_exists_check(self):
        self.public_source()
        catalog = PublicCatalog(self.root)
        skill = catalog.skills("Male Slayer")[0]
        self.assertEqual(catalog.resource_candidates(skill), ())
        with patch.object(Path, "is_file", side_effect=AssertionError("network stat repeated")):
            self.assertEqual(catalog.resource_candidates(skill), ())

    def test_recording_filename_index_visits_only_the_requested_owner_once(self):
        self.public_source()
        base = self.root / "Replay/SkillReplay"
        for owner, name in (("Swordman", "Skill Male Slayer"), ("Archer", "Skill Archer")):
            (base / owner).mkdir(parents=True)
            (base / owner / (name + ".rep")).write_bytes(b"metadata-only fixture")
        catalog = PublicCatalog(self.root)
        import os
        original = os.scandir
        visited = []
        def record(path):
            visited.append(Path(path))
            return original(path)
        male = catalog.skills("Male Slayer")[0]
        archer = catalog.skills("Archer")[0]
        with patch("dfo_reader.public_catalog.os.scandir", side_effect=record):
            self.assertEqual(len(catalog.replay_candidates(male, "Male Slayer")), 1)
            self.assertEqual(len(catalog.replay_candidates(male, "Male Slayer")), 1)
            self.assertEqual(visited, [base / "Swordman"])
            self.assertEqual(len(catalog.replay_candidates(archer, "Archer")), 1)
        self.assertEqual(visited, [base / "Swordman", base / "Archer"])


if __name__ == "__main__":
    unittest.main()
