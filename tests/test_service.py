"""Service tests verify honest preview labels, fixed positions and source timing."""
from __future__ import annotations

import json
from dataclasses import replace
import sqlite3
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT), str(PROJECT / "vendor")]
from dfo_reader.npk import NPK_MAGIC, NPK_NAME_KEY
from dfo_reader.service import ReaderError, ReaderService


SKIN = "sprite_character_swordman_equipment_avatar_skin.npk"
IMG = "sprite/character/swordman/equipment/avatar/skin/sm_body0000.img"


def image(colors=((255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)), *, x=4, y=6, size=(1, 1)):
    rows, payloads = [], []
    for r, g, b, a in colors:
        data = zlib.compress(bytes((b, g, r, a)) * (size[0] * size[1]))
        rows.append(struct.pack("<9i", 16, 6, *size, len(data), x, y, 10, 10))
        payloads.append(data)
    return b"Neople Img File\0" + struct.pack("<4i", len(rows) * 36, 0, 2, len(rows)) + b"".join(rows + payloads)


def npk(entries):
    position = 20 + 264 * len(entries)
    rows, data = [], []
    for name, payload in entries:
        field = name.encode().ljust(256, b"\0")
        field = bytes(a ^ b for a, b in zip(field, NPK_NAME_KEY))
        rows.append(struct.pack("<II", position, len(payload)) + field)
        data.append(payload)
        position += len(payload)
    return NPK_MAGIC + struct.pack("<I", len(entries)) + b"".join(rows + data)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.packs = self.root / "ImagePacks2"
        self.packs.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def write_pack(self, name, entries):
        path = self.packs / name
        path.write_bytes(npk(entries))
        return path

    def setup_body(self):
        self.write_pack(SKIN, [(IMG, image()), (IMG.replace("0000", "0001"), image(x=7))])
        for part in ("coat", "pants", "shoes", "hair"):
            self.write_pack(SKIN.replace("skin.npk", part + ".npk"),
                            [(IMG.replace("/skin/", "/" + part + "/").replace("body0000", part + "0000a"), image(x=6))])

    def source(self, *, delay=True, missing=False, transformed=False):
        scripts = self.root / "scripts"
        ani = "#PVF_File\n[FRAME MAX] 2\n[FRAME000]\n[IMAGE] `" + IMG + "` 2\n[IMAGE POS] 3 -2\n"
        ani += "[DELAY] 40\n" if delay else ""
        ani += "[IMAGE RATE] 2.0 1.0\n" if transformed else ""
        ani += "[FRAME001]\n[IMAGE] `" + ("sprite/missing.img" if missing else IMG) + "` 0\n[DELAY] 160\n"
        sources = {
            "character/character.lst": "#PVF_File\n0 `swordman/swordman.chr`\n",
            "character/swordman/swordman.chr": "#PVF_File\n[job] `[swordman]`\n[name] `來源角色`\n[growtype name] `基本職業` `來源轉職`\n[stand animation] `animation/stand.ani`\n",
            "character/swordman/animation/stand.ani": ani,
            "character/swordman/animation/second.ani": "#PVF_File\n[FRAME MAX] 1\n[FRAME000]\n[IMAGE] `" + IMG + "` 1\n[DELAY] 275\n",
            "skill/swordmanskill.lst": "#PVF_File\n10 `swordman/direct.skl`\n11 `swordman/dynamic.skl`\n",
            "skill/swordman/direct.skl": "#PVF_File\n[name] `來源技能`\n[animation] `character/swordman/animation/stand.ani` `character/swordman/animation/second.ani`\n",
            "skill/swordman/dynamic.skl": "#PVF_File\n[name] `動態技能`\n[script] `sqr/state.nut`\n",
            "sqr/state.nut": "function state() { return 0; }",
        }
        for name, text in sources.items():
            path = scripts / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return scripts

    def test_scan_reads_names_only_and_correct_gender_pairs(self):
        names = [SKIN, SKIN.replace("_equipment_", "_atequipment_"),
                 "sprite_character_fighter_equipment_avatar_skin.npk",
                 "sprite_character_fighter_atequipment_avatar_skin.npk",
                 "sprite_character_mage_equipment_avatar_skin.npk",
                 "sprite_character_mage_atequipment_avatar_skin.npk",
                 "sprite_character_swordman_effect_guard.npk",
                 "sprite_character_swordman_effect_atguard.npk",
                 "sprite_character_swordman_effect_attack.npk"]
        for name in names:
            (self.packs / name).write_bytes(b"not a real archive; scan must not open it")
        with patch("dfo_reader.service.NpkArchive", side_effect=AssertionError("eager archive read")):
            snapshot = ReaderService().scan(self.root)
        characters = {c.id: c for c in snapshot.characters}
        self.assertIn("男", characters["swordman"].label)
        self.assertIn("女", characters["atswordman"].label)
        self.assertIn("女", characters["fighter"].label)
        self.assertIn("男", characters["atfighter"].label)
        self.assertIn("女", characters["mage"].label)
        self.assertIn("男", characters["atmage"].label)
        male_actions = characters["swordman"].jobs[0].actions
        female_actions = characters["atswordman"].jobs[0].actions
        self.assertTrue(any(a.id.endswith("effect_attack.npk") for a in male_actions))
        self.assertFalse(any(a.id.endswith("effect_atguard.npk") for a in male_actions))
        self.assertTrue(any(a.id.endswith("effect_atguard.npk") for a in female_actions))
        self.assertTrue(all("職業資料未解析" in c.jobs[0].label for c in snapshot.characters))

    def test_sheet_preserves_unknown_timing_clothes_and_fixed_anchor(self):
        self.setup_body()
        service = ReaderService()
        snapshot = service.scan(self.root)
        character = snapshot.characters[0]
        job = character.jobs[0]
        clip = service.load_clip(character.id, job.id, job.actions[0].id)
        self.assertEqual(len(clip.frames), 3)
        self.assertTrue(all(f.duration_ms is None for f in clip.frames))
        self.assertIsNone(clip.duration_ms)
        self.assertEqual((clip.timing_source, clip.sequence_source), ("preview_only", "image_sheet"))
        self.assertEqual(clip.preview_frame_ms, 100)
        self.assertEqual([f.image_index for f in clip.frames], [0, 1, 2])
        self.assertEqual([f.source_index for f in clip.frames], [0, 1, 2])
        self.assertEqual([l.kind for l in clip.frames[0].layers], ["body"] + ["clothes"] * 4)
        self.assertEqual((clip.frames[0].layers[0].x, clip.frames[0].layers[0].y), (-1, 1))
        self.assertTrue(all("#IMG0" in l.source and "::sprite/" in l.source for l in clip.frames[0].layers))
        self.assertEqual(len(clip.variants), 2)
        second = service.load_clip(character.id, job.id, clip.variants[1].id)
        self.assertEqual(second.selected_variant, clip.variants[1].id)
        self.assertEqual(second.frames[0].layers[0].x, 2)
        self.assertEqual(len(second.variants), 2)

    def test_oversized_clip_keeps_variants_without_silent_truncation(self):
        self.setup_body()
        service = ReaderService(max_clip_bytes=1)
        character = service.scan(self.root).characters[0]
        clip = service.load_clip(character.id, character.jobs[0].id, character.jobs[0].actions[0].id)
        self.assertEqual(clip.frames, ())
        self.assertEqual(len(clip.variants), 2)
        self.assertTrue(any("未載入任何幀" in note and "未截短" in note for note in clip.notes))

    def test_explicit_ani_uses_source_order_indices_delays_and_positions(self):
        self.setup_body()
        service = ReaderService()
        service.set_scripts_root(self.source())
        snapshot = service.scan(self.root)
        character = snapshot.characters[0]
        self.assertEqual(character.label, "來源角色")
        self.assertEqual([j.label for j in character.jobs[:2]], ["基本職業", "來源轉職"])
        action = next(a for a in character.jobs[0].actions if a.kind == "來源動作")
        clip = service.load_clip(character.id, character.jobs[0].id, action.id)
        self.assertEqual([f.source_index for f in clip.frames], [0, 1])
        self.assertEqual([f.image_index for f in clip.frames], [2, 0])
        self.assertEqual([f.duration_ms for f in clip.frames], [40, 160])
        self.assertEqual(clip.duration_ms, 200)
        self.assertEqual((clip.timing_source, clip.sequence_source), ("source", "animation_script"))
        self.assertEqual(clip.frames[0].layers[0].image.getpixel((0, 0)), (0, 0, 255, 255))
        self.assertEqual((clip.frames[0].layers[0].x, clip.frames[0].layers[0].y), (2, -1))
        self.assertEqual((clip.frames[1].layers[0].x, clip.frames[1].layers[0].y), (-1, 1))

    def test_multiple_skill_references_are_individual_variants(self):
        self.setup_body()
        service = ReaderService()
        service.set_scripts_root(self.source())
        character = service.scan(self.root).characters[0]
        job = character.jobs[0]
        skill = next(a for a in job.actions if a.label == "來源技能")
        clip = service.load_clip(character.id, job.id, skill.id)
        self.assertEqual(len(clip.variants), 2)
        self.assertEqual(len(clip.frames), 2)  # first ANI only; not a concatenation
        alternate = service.load_clip(character.id, job.id, clip.variants[1].id)
        self.assertEqual(len(alternate.frames), 1)
        self.assertEqual(alternate.duration_ms, 275)
        self.assertEqual(alternate.frames[0].image_index, 1)
        self.assertTrue(any("不會被串成" in note for note in alternate.notes))
        dynamic = next(a for a in job.actions if a.label == "動態技能")
        self.assertFalse(dynamic.available)

    def test_missing_delay_stays_unknown_and_missing_image_keeps_frame(self):
        self.setup_body()
        service = ReaderService()
        service.set_scripts_root(self.source(delay=False, missing=True))
        character = service.scan(self.root).characters[0]
        job = character.jobs[0]
        action = next(a for a in job.actions if a.kind == "來源動作")
        clip = service.load_clip(character.id, job.id, action.id)
        self.assertEqual(len(clip.frames), 2)
        self.assertIsNone(clip.frames[0].duration_ms)
        self.assertEqual(clip.frames[1].duration_ms, 160)
        self.assertEqual(clip.frames[1].layers, ())
        self.assertEqual(clip.frames[1].image_index, 0)
        self.assertIsNone(clip.duration_ms)
        self.assertEqual(clip.timing_source, "preview_only")
        self.assertTrue(any("缺圖不會被移除" in note for note in clip.notes))

    def test_unapplied_source_transforms_are_explained(self):
        self.setup_body()
        service = ReaderService()
        service.set_scripts_root(self.source(transformed=True))
        character = service.scan(self.root).characters[0]
        job = character.jobs[0]
        action = next(a for a in job.actions if a.kind == "來源動作")
        clip = service.load_clip(character.id, job.id, action.id)
        self.assertTrue(any("未套用這些變形" in note for note in clip.notes))
        self.assertEqual(clip.duration_ms, 200)

    def test_cancellation_and_chinese_errors(self):
        service = ReaderService()
        with self.assertRaises(ReaderError):
            service.load_clip("x", "x", "x")
        with self.assertRaises(ReaderError):
            service.set_scripts_root(self.root / "does-not-exist")
        service.set_scripts_root(None)
        self.setup_body()
        def cancelled(message):
            raise RuntimeError("cancelled by UI")
        with self.assertRaisesRegex(RuntimeError, "cancelled by UI"):
            service.scan(self.root, cancelled)
        character = service.scan(self.root).characters[0]
        with self.assertRaises(ReaderError):
            service.load_clip("another-character", character.jobs[0].id, character.jobs[0].actions[0].id)
        with self.assertRaisesRegex(RuntimeError, "cancelled by UI"):
            service.load_clip(character.id, character.jobs[0].id, character.jobs[0].actions[0].id, cancelled)
        service.close()

    def test_public_skills_keep_body_tables_reachable_without_inventing_sequences(self):
        self.setup_body()
        female_skin = SKIN.replace("_equipment_", "_atequipment_")
        self.write_pack(female_skin, [(IMG.replace("/swordman/equipment/", "/swordman/atequipment/"), image())])
        data = self.packs / "数据列表"
        data.mkdir()
        rows = []
        bases = (("Male Slayer", "男來源", "swordman"), ("Female Slayer", "女來源", "swordman"),
                 ("Creator", "缔造者", "mage"), ("Dark Knight", "黑暗武士", "swordman"))
        for number, (base, label, family) in enumerate(bases, 1):
            rows.append({"pageid": number, "title": base + " source skill", "type": "Active", "removed": False,
                "url": "https://example.test/" + str(number), "revid": number, "revision_timestamp": "2026-01-01Z",
                "owners": [{"base": base, "base_cn": label, "name": base + " source job", "name_cn": base + " source job", "family": family}]})
        rows.append({**rows[0], "pageid": 99, "title": "Removed source skill", "removed": True})
        (data / "公开技能目录.json").write_text(json.dumps(rows), encoding="utf-8")
        service = ReaderService()
        snapshot = service.scan(self.root)
        characters = {character.id: character for character in snapshot.characters}
        self.assertEqual(len(characters), 4)
        male = characters["public:Male Slayer"]
        female = characters["public:Female Slayer"]
        for character, skin in ((male, SKIN), (female, female_skin)):
            actions = character.jobs[0].actions
            self.assertTrue(actions[0].available)
            self.assertIn("角色共用，非此技能", actions[0].label)
            self.assertEqual(actions[0].id, "npk:" + skin)
            skill = next(action for action in actions if action.kind == "公開技能")
            self.assertFalse(skill.available)
            self.assertIn("沒有可播放序列", skill.detail)
            self.assertIn("https://example.test/", skill.detail)
            self.assertNotIn("Removed source skill", [action.label for action in actions])
        for name in ("Creator", "Dark Knight"):
            character = characters["public:" + name]
            self.assertFalse(any(action.available for job in character.jobs for action in job.actions))
        clip = service.load_clip(male.id, male.jobs[0].id, male.jobs[0].actions[0].id)
        self.assertEqual(len(clip.frames), 3)
        self.assertEqual(clip.sequence_source, "image_sheet")

    def test_missing_public_skill_file_preserves_original_image_browser(self):
        self.setup_body()
        data = self.packs / "数据列表"
        data.mkdir()
        (data / "公开职业目录.json").write_text("[]", encoding="utf-8")
        snapshot = ReaderService().scan(self.root)
        self.assertEqual(snapshot.characters[0].id, "swordman")
        self.assertTrue(snapshot.characters[0].jobs[0].actions[0].available)
        (data / "公开技能目录.json").write_text('[{"pageid":1,"title":"Broken","owners":[42]}]', encoding="utf-8")
        snapshot = ReaderService().scan(self.root)
        self.assertEqual(snapshot.characters[0].id, "swordman")
        self.assertTrue(snapshot.characters[0].jobs[0].actions[0].available)

    def _public_replay(self, *, name="Test Skill", filename="TestSkill.rep"):
        self.setup_body()
        data = self.packs / "数据列表"
        data.mkdir()
        row = {"pageid": 44, "title": name, "type": "Active", "removed": False,
               "url": "https://example.test/skill", "revid": 123, "revision_timestamp": "2026-01-01Z",
               "owners": [{"base": "Male Slayer", "base_cn": "Male source", "name": "Test job", "name_cn": "Test job", "family": "swordman"}]}
        (data / "公开技能目录.json").write_text(json.dumps([row]), encoding="utf-8")
        folder = self.root / "Replay/SkillReplay/Swordman"
        folder.mkdir(parents=True)
        path = folder / filename
        path.write_bytes(b"independent mocked replay source")
        return path

    def _mock_replay(self, *, scale=1, rgba=(255, 255, 255, 255)):
        from dfo_reader.skill_replay import ReplayLayer, ReplayFrame, SkillReplay
        first = ReplayLayer(IMG, 2, 20, 30, 5, 8, scale, scale, 0, rgba, 0, "body", 3)
        second = ReplayLayer(IMG, 2, 21, 30, 5, 8, scale, scale, 0, rgba, 0, "body", 3)
        return SkillReplay("fixture.rep", 1.4, (ReplayFrame(10, 11, (first,), (3,)),
                            ReplayFrame(21, 0, (second,), (3,))), (IMG,), 21, (), ())

    def test_replay_source_ticks_and_preview_intervals_never_become_native_milliseconds(self):
        path = self._public_replay()
        service = ReaderService(max_clip_bytes=4)  # one unique 1-pixel sprite; repeated frames share it
        character = service.scan(self.root).characters[0]
        action = next(a for a in character.jobs[0].actions if a.label == "Test Skill")
        self.assertTrue(action.available)
        with patch("dfo_reader.skill_replay.load_replay", return_value=self._mock_replay()) as reader:
            clip = service.load_clip(character.id, character.jobs[0].id, action.id)
        self.assertEqual(reader.call_args.args[0], str(path))
        self.assertEqual([f.duration_ms for f in clip.frames], [None, None])
        self.assertEqual([f.source_tick for f in clip.frames], [10, 21])
        self.assertEqual([f.preview_duration_ms for f in clip.frames], [11, 0])
        self.assertIsNone(clip.duration_ms)
        self.assertEqual((clip.timing_source, clip.sequence_source), ("replay_preview", "client_replay"))
        self.assertEqual([(f.layers[0].x, f.layers[0].y) for f in clip.frames], [(25, 38), (26, 38)])
        self.assertEqual((clip.frames[0].layers[0].render_transform.offset_x, clip.frames[0].layers[0].render_transform.offset_y), (-1, -2))
        self.assertIs(clip.frames[0].layers[0].image, clip.frames[1].layers[0].image)
        self.assertIn('"command_id":3', clip.frames[0].layers[0].source)
        self.assertIn('"recorded_xy":[20,30]', clip.frames[0].layers[0].source)
        layer = clip.frames[0].layers[0]
        self.assertEqual((layer.x + layer.render_transform.offset_x, layer.y + layer.render_transform.offset_y), (24, 36))
        self.assertEqual(path.read_bytes(), b"independent mocked replay source")

    def test_replay_renderer_defers_scale_rgba_and_pivot_without_allocating_scaled_images(self):
        self._public_replay()
        service = ReaderService()
        character = service.scan(self.root).characters[0]
        with patch("dfo_reader.skill_replay.load_replay", return_value=self._mock_replay(scale=2, rgba=(255, 255, 128, 128))):
            clip = service.load_clip(character.id, character.jobs[0].id, "public-skill:Male Slayer:44")
        layer = clip.frames[0].layers[0]
        self.assertEqual((layer.x, layer.y, layer.image.size), (25, 38, (1, 1)))
        self.assertEqual(layer.image.getpixel((0, 0)), (0, 0, 255, 255))
        state = layer.render_transform
        self.assertEqual((state.scale_x, state.scale_y, state.rgba), (2, 2, (255, 255, 128, 128)))
        self.assertEqual((layer.x + state.offset_x * state.scale_x, layer.y + state.offset_y * state.scale_y), (23, 34))
        tiny = ReaderService(max_clip_bytes=4)
        character = tiny.scan(self.root).characters[0]
        with patch("dfo_reader.skill_replay.load_replay", return_value=self._mock_replay(scale=18)):
            large_scale = tiny.load_clip(character.id, character.jobs[0].id, "public-skill:Male Slayer:44")
        self.assertEqual(len(large_scale.frames), 2)
        self.assertEqual(large_scale.frames[0].layers[0].image.size, (1, 1))

    def test_recording_browser_keeps_unmapped_filenames_and_rejects_partial_bad_replays(self):
        from dfo_reader.skill_replay import ReplayFormatError
        self._public_replay(filename="OtherRecording_VP1.rep")
        service = ReaderService()
        character = service.scan(self.root).characters[0]
        job = next(j for j in character.jobs if j.label == "技能回放（錄製檔）")
        self.assertEqual(job.actions[0].label, "OtherRecording_VP1")
        with patch("dfo_reader.skill_replay.load_replay", side_effect=ReplayFormatError("fixture boundary")):
            clip = service.load_clip(character.id, job.id, job.actions[0].id)
        self.assertEqual(clip.frames, ())
        self.assertTrue(any("沒有產生部分或猜測幀" in note for note in clip.notes))
        self.assertEqual(len(clip.variants), 1)

    def test_replay_viewport_is_source_metadata_and_offscreen_layers_are_preserved(self):
        self._public_replay()
        service = ReaderService()
        character = service.scan(self.root).characters[0]
        replay = self._mock_replay()
        offscreen = replace(replay.frames[0].layers[0], x=5000)
        first = replace(replay.frames[0], layers=(offscreen,), clip_events=((0, (0, 0, 800, 600)),))
        replay = replace(replay, frames=(first,) + replay.frames[1:], viewport=(0, 0, 800, 600))
        with patch("dfo_reader.skill_replay.load_replay", return_value=replay):
            clip = service.load_clip(character.id, character.jobs[0].id, "public-skill:Male Slayer:44")
        self.assertEqual(clip.source_viewport, (0, 0, 800, 600))
        self.assertEqual(clip.frames[0].layers[0].x, 5005)
        self.assertIsNone(clip.frames[0].image_index)  # offscreen body must not become a visible pose index
        self.assertIn('"frame_clip_events"', clip.frames[0].layers[0].source)
        self.assertTrue(any("並非已重現每個 draw" in note for note in clip.notes))

    def test_recording_browser_works_without_the_optional_public_catalog(self):
        path = self._public_replay(filename="Unmapped_VP1.rep")
        (self.packs / "数据列表/公开技能目录.json").unlink()
        service = ReaderService()
        character = service.scan(self.root).characters[0]
        self.assertEqual(character.id, "swordman")
        job = next(j for j in character.jobs if j.id.endswith('#recordings'))
        self.assertEqual(job.actions[0].label, "Unmapped_VP1")
        with patch("dfo_reader.skill_replay.load_replay", return_value=self._mock_replay()):
            clip = service.load_clip(character.id, job.id, job.actions[0].id)
        self.assertEqual(len(clip.frames), 2)
        self.assertEqual(clip.source_paths[0], str(path))

    def test_skill_candidate_is_an_independent_sheet_and_wrong_gender_is_not_selected(self):
        self._public_replay()
        (self.root / "Replay/SkillReplay/Swordman/TestSkill.rep").unlink()
        good = "sprite_character_swordman_effect_testskill.npk"
        bad = "sprite_character_swordman_effect_attestskill.npk"
        entry = "sprite/character/swordman/effect/testskill/effect.img"
        self.write_pack(good, [(entry, image())])
        self.write_pack(bad, [(entry, image())])
        database = self.packs / "数据列表/DFO资源关系.sqlite"
        with sqlite3.connect(database) as connection:
            connection.executescript("CREATE TABLE packages(id INTEGER,filename TEXT);"
                "CREATE TABLE relations(skill_id INTEGER,package_id INTEGER,evidence TEXT,relation_type TEXT,detail TEXT);")
            connection.executemany("INSERT INTO packages VALUES(?,?)", [(1, good), (2, bad)])
            connection.executemany("INSERT INTO relations VALUES(?,?,?,?,?)", [(44, 1, "name", "lexical_candidate", "pending"), (44, 2, "name", "lexical_candidate", "opposite gender")])
        connection.close()
        service = ReaderService()
        character = service.scan(self.root).characters[0]
        action = next(a for a in character.jobs[0].actions if a.label == "Test Skill")
        self.assertEqual(action.kind, "技能候選圖表")
        clip = service.load_clip(character.id, character.jobs[0].id, action.id)
        self.assertEqual(clip.sequence_source, "candidate_image_sheet")
        self.assertTrue(all(frame.duration_ms is None for frame in clip.frames))
        self.assertTrue(all(layer.kind == "effects" for frame in clip.frames for layer in frame.layers))
        self.assertTrue(any("未核實為此技能" in note for note in clip.notes))
        self.assertFalse(any(bad in choice.id for choice in clip.variants))

    def test_large_recording_keeps_lossless_encoded_sources_and_exact_original_sizes(self):
        from dfo_reader.skill_replay import ReplayFrame
        from io import BytesIO
        from PIL import Image
        self._public_replay()
        self.write_pack(SKIN, [(IMG, image(size=(128, 128)))])
        replay = self._mock_replay()
        source = replay.frames[0].layers[0]
        frames = tuple(ReplayFrame(10 + index * 10, 10 if index < 2 else 0,
                                  (replace(source, image_index=index),), (3,)) for index in range(3))
        replay = replace(replay, frames=frames, duration_ticks=30)
        service = ReaderService(max_clip_bytes=64 * 1024)
        character = service.scan(self.root).characters[0]
        with patch("dfo_reader.skill_replay.load_replay", return_value=replay):
            clip = service.load_clip(character.id, character.jobs[0].id, "public-skill:Male Slayer:44")
        self.assertEqual(len(clip.frames), 3)  # 192 KiB raw source does not require 192 KiB retained RGBA
        layers = [frame.layers[0] for frame in clip.frames]
        self.assertTrue(all(isinstance(layer.image, bytes) and layer.image.startswith(b'\x89PNG') for layer in layers))
        self.assertTrue(all(layer.image_size == (128, 128) for layer in layers))
        self.assertLess(sum(len(layer.image) for layer in layers), 64 * 1024)
        with Image.open(BytesIO(layers[0].image)) as pixels:
            self.assertEqual(pixels.convert('RGBA').getpixel((0, 0)), (255, 0, 0, 255))
        self.assertTrue(all(frame.duration_ms is None for frame in clip.frames))
        smaller = ReaderService(max_clip_bytes=32 * 1024)
        character = smaller.scan(self.root).characters[0]
        with patch("dfo_reader.skill_replay.load_replay", return_value=replay):
            refused = smaller.load_clip(character.id, character.jobs[0].id, "public-skill:Male Slayer:44")
        self.assertEqual(refused.frames, ())
        self.assertTrue(any('單張來源圖' in note for note in refused.notes))
        capped = ReaderService(max_clip_bytes=64 * 1024, max_replay_encoded_bytes=1)
        character = capped.scan(self.root).characters[0]
        with patch("dfo_reader.skill_replay.load_replay", return_value=replay):
            refused = capped.load_clip(character.id, character.jobs[0].id, "public-skill:Male Slayer:44")
        self.assertEqual(refused.frames, ())
        self.assertTrue(any('壓縮資料預算' in note for note in refused.notes))


if __name__ == "__main__":
    unittest.main()
