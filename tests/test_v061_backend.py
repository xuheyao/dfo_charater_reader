"""Source-preserving character tracks, icon fallback and guarded glow hints."""
from dataclasses import asdict, replace
import hashlib
import json
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from dfo_reader import action_projects as projects
from dfo_reader.contracts import ThumbnailCell
from dfo_reader.keyframes import build_segments
from dfo_reader.render_hints import INFIGHTER_GLOW_ENTRY, reviewed_preview_composition, reviewed_preview_geometry
from dfo_reader.service import ReaderError, ReaderService
from dfo_reader.skill_replay import ReplayFrame
from dfo_reader.job_variants import PROFILE_FACTS, basic_change_evidence, replay_profile


class ReferencedCharacterTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    _public_replay = fixtures.ServiceTests._public_replay
    _mock_replay = fixtures.ServiceTests._mock_replay

    def source_clip(self):
        self._public_replay()
        fx = "sprite/character/swordman/effect/fixture.img"
        coat = fixtures.IMG.replace("/skin/", "/coat/").replace("body0000", "coat0000a")
        self.write_pack("sprite_character_swordman_effect_fixture.npk", [(fx, fixtures.image())])
        self.reader = ReaderService()
        self.addCleanup(self.reader.close)
        self.character = self.reader.scan(self.root).characters[0]
        raw = self._mock_replay(scale=-2)
        body = raw.frames[0].layers[0]
        frames = []
        for number, (x, tick, duration) in enumerate(((20, 10, 10), (40, 20, 20), (80, 40, 0))):
            actor = replace(body, x=x)
            frames.append(ReplayFrame(tick, duration,
                (actor, replace(actor, image_path=fx, role="effects"),
                 replace(actor, image_path=coat, role="clothes"),
                 replace(actor, image_path=fx, role="scene")), (3,)))
        raw = replace(raw, frames=tuple(frames), strings=(fixtures.IMG, coat, fx), viewport=(0, 0, 800, 600))
        with patch("dfo_reader.skill_replay.load_replay", return_value=raw):
            clip = self.reader.load_clip(self.character.id, self.character.jobs[0].id, "public-skill:Male Slayer:44")
        reference = projects.SourceClipRef(self.character.id, self.character.jobs[0].id, "public-skill:Male Slayer:44")
        return clip, reference, raw

    def test_source_copy_retains_movement_layers_and_sample_timing_without_fx_or_redecode(self):
        clip, reference, raw = self.source_clip()
        before = asdict(raw)
        action = projects.duplicate_character_clip(clip, reference, source_key=self.reader.current_catalog().source_key)
        self.assertEqual(len(action.segments), 2)
        self.assertEqual(action.segments[0].source_indices, (0, 1))
        self.assertEqual(action.segments[0].source_durations_ms, (None, None))
        self.assertEqual(action.segments[0].source_preview_durations_ms, (10, 20))
        with patch.object(self.reader, "load_clip", side_effect=AssertionError("must reuse live decoded recording")):
            result = self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(action), source_clip=clip)
        self.assertEqual([frame.source_index for frame in result.frames], [0, 1, 2])
        self.assertEqual([frame.source_tick for frame in result.frames], [10, 20, 40])
        self.assertEqual([frame.duration_ms for frame in result.frames], [10, 20, 0])
        self.assertEqual([frame.local_segment_index for frame in result.frames], [0, 0, 1])
        self.assertEqual([frame.layers[0].x for frame in result.frames], [25, 45, 85])
        for source, copied in zip(clip.frames, result.frames):
            expected = [layer for layer in source.layers if layer.kind in ("body", "clothes")]
            self.assertEqual(list(copied.layers), expected)
            self.assertTrue(all(a is b for a, b in zip(copied.layers, expected)))
        self.assertEqual(asdict(raw), before)
        self.assertEqual(result.source_viewport, clip.source_viewport)
        spans = build_segments(result.frames, [frame.duration_ms for frame in result.frames])
        self.assertEqual([(span.first_sample, span.last_sample, span.duration_ms) for span in spans], [(0, 1, 30), (2, 2, 0)])

    def test_selected_spans_filter_outfit_and_hidden_tracks_roundtrip_and_reload(self):
        clip, reference, raw = self.source_clip()
        hidden = (projects.layer_track_key(clip.frames[0].layers[0]),)
        action = projects.duplicate_character_clip(clip, reference, (0,), hidden_tracks=hidden, clothes_visible=False)
        store = projects.LocalLibraryStore(self.root / "actions.json")
        store.save(projects.LocalLibrary(actions=(action,)))
        loaded = store.load().actions[0]
        self.assertEqual(loaded, action)
        self.assertNotIn("effect_fixture.npk", (self.root / "actions.json").read_text(encoding="utf-8"))
        with patch("dfo_reader.skill_replay.load_replay", return_value=raw):
            result = self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(loaded))
        self.assertEqual(len(result.frames), 2)
        self.assertTrue(all(not frame.layers for frame in result.frames))
        self.assertEqual(result.duration_ms, 30)

    def test_duration_edit_is_local_schedule_and_image_edit_does_not_destroy_source(self):
        clip, reference, raw = self.source_clip()
        action = projects.duplicate_character_clip(clip, reference)
        edited = projects.update_segment(action, 0, duration_ms=60)
        result = self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(edited), source_clip=clip)
        self.assertEqual([frame.duration_ms for frame in result.frames], [20, 40, 0])
        self.assertEqual(edited.segments[0].source_preview_durations_ms, (10, 20))
        self.assertEqual([frame.preview_duration_ms for frame in result.frames], [10, 20, 0])
        with self.assertRaises(projects.ActionProjectError):
            projects.update_segment(action, 0, image_index=1)

    def test_changed_source_foreign_root_and_reference_budget_fail_explicitly(self):
        clip, reference, raw = self.source_clip()
        action = projects.duplicate_character_clip(clip, reference)
        changed = replace(raw, frames=(replace(raw.frames[0], tick=11),) + raw.frames[1:])
        # The changed mocked parse represents a changed source file; retention
        # deliberately reuses the original parse while that file is unchanged.
        mock_source = self.root / "Replay/SkillReplay/Swordman/TestSkill.rep"
        original_bytes = mock_source.read_bytes()
        mock_source.write_bytes(b"mocked replay with changed observed tick")
        with patch("dfo_reader.skill_replay.load_replay", return_value=changed):
            with self.assertRaisesRegex(ReaderError, "已改變"):
                self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(action))
        foreign = replace(action, segments=tuple(replace(segment, source_ref=replace(segment.source_ref, source_key="foreign")) for segment in action.segments))
        with self.assertRaisesRegex(ReaderError, "其他資料來源"):
            self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(foreign))
        # Restore the original recording for the independent raster-budget case.
        mock_source.write_bytes(original_bytes)
        with patch("dfo_reader.skill_replay.load_replay", return_value=raw):
            clip = self.reader.load_clip(self.character.id, self.character.jobs[0].id, reference.action_id)
        self.reader.max_clip_bytes = 1
        with self.assertRaisesRegex(ReaderError, "預算"):
            self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(action), source_clip=clip)

    def test_copy_of_referenced_local_clip_keeps_original_ancestry(self):
        clip, reference, raw = self.source_clip()
        action = projects.duplicate_character_clip(clip, reference)
        local = self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(action), source_clip=clip)
        copied = projects.duplicate_character_clip(local, action.source_ref, (1,))
        self.assertEqual(len(copied.segments), 1)
        self.assertEqual(copied.segments[0].source_indices, (2,))
        self.assertEqual(copied.segments[0].source_ref.action_id, reference.action_id)
        self.assertEqual(copied.segments[0].render_mode, "source_samples")

    def test_saved_pose_copy_keeps_filters_and_legacy_schema_remains_readable(self):
        clip, reference, raw = self.source_clip()
        action = projects.duplicate_clip(clip, reference)
        local = self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(action))
        hidden = (projects.layer_track_key(local.frames[0].layers[0]),)
        copied = projects.duplicate_character_clip(local, action.source_ref, (0,), hidden_tracks=hidden, clothes_visible=False)
        result = self.reader.build_custom_clip(self.character.id, projects.local_action_to_definition(copied))
        self.assertTrue(all(not frame.layers for frame in result.frames))
        path = self.root / "legacy.json"
        path.write_text(json.dumps({"format": "dfo-reader-local-library", "schema_version": 1, "actions": [], "presets": []}), encoding="utf-8")
        store = projects.LocalLibraryStore(path)
        self.assertEqual(store.load(), projects.LocalLibrary())
        store.save(projects.LocalLibrary(actions=(copied,)))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["schema_version"], 2)


class IconAndHintTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    _public_replay = fixtures.ServiceTests._public_replay

    def reader(self):
        self._public_replay()
        path = self.packs / "数据列表/公开技能目录.json"
        rows = json.loads(path.read_text(encoding="utf-8"))
        rows[0]["url"] = "https://wiki.dfo-world.com/view/Test_Skill"
        path.write_text(json.dumps(rows), encoding="utf-8")
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        return reader, character

    def test_unmapped_icon_and_changed_native_icon_use_attributed_wiki_source(self):
        reader, character = self.reader()
        from PIL import Image
        pixels = Image.new("RGBA", (28, 28), (1, 2, 3, 255))
        wiki = ThumbnailCell("", "", pixels, "ok", ("https://wiki.dfo.world/view/Test_Skill",), icon_kind="wiki_reference_icon")
        action = "public-skill:Male Slayer:44"
        with patch("dfo_reader.wiki_icons.reference_icon", return_value=wiki) as provider:
            result = reader.skill_icon(character.id, action)
            self.assertEqual((result.id, result.icon_kind, result.status), (action, "wiki_reference_icon", "ok"))
            provider.assert_called_once()
        reader._thumbnail_cache.clear()
        native = {"archive_id": fixtures.SKIN, "entry_name": fixtures.IMG, "image_index": 0,
            "pixel_sha256": "0" * 64, "size": (10, 10), "reference_url": "https://wiki.dfo.world/images/test.png",
            "reference_sha1": "0" * 40, "match_indices": (0,), "evidence": "fixture"}
        with patch.dict("dfo_reader.skill_icons.ICON_REFERENCES", {("Male Slayer", 44): native}), \
             patch("dfo_reader.wiki_icons.reference_icon", return_value=wiki):
            result = reader.skill_icon(character.id, action)
        self.assertEqual(result.icon_kind, "wiki_reference_icon")
        self.assertTrue(any("原生圖示診斷" in note for note in result.notes))

    def test_bulk_preparation_is_explicit_bounded_and_same_character(self):
        reader, character = self.reader()
        with patch("dfo_reader.wiki_icons.prepare_references", return_value={}) as prepare:
            reader.prepare_skill_icons(character.id, ("public-skill:Male Slayer:44",))
        self.assertEqual(prepare.call_args.args[0], (("Test Skill", "https://wiki.dfo-world.com/view/Test_Skill"),))
        for actions in (("unknown",), ("public-skill:Male Slayer:44",) * 129):
            with self.assertRaises(ReaderError):
                reader.prepare_skill_icons(character.id, actions)

    def test_glow_hint_requires_exact_entry_index_size_and_unmodified_pixels(self):
        from PIL import Image
        pixels = Image.new("RGBA", (2, 1), (7, 7, 7, 255))
        digest = hashlib.sha256(pixels.tobytes()).hexdigest()
        with patch.dict("dfo_reader.render_hints.INFIGHTER_GLOW_GUARDS", {6: ((2, 1), digest)}, clear=True):
            self.assertEqual(reviewed_preview_composition(INFIGHTER_GLOW_ENTRY, 6, pixels), "glow")
            self.assertEqual(reviewed_preview_composition(INFIGHTER_GLOW_ENTRY.replace("growtype", "avatar/coat"), 6, pixels), "")
            changed = pixels.copy(); changed.putpixel((0, 0), (8, 7, 7, 255))
            self.assertEqual(reviewed_preview_composition(INFIGHTER_GLOW_ENTRY, 6, changed), "")
        self.assertEqual(pixels.getpixel((0, 0)), (7, 7, 7, 255))

    def test_quarter_hint_is_scoped_to_reviewed_pixels_mode_pivot_and_offsets(self):
        from PIL import Image
        pixels = Image.new("RGBA", (2, 1), (0, 255, 102, 255))
        entry = "sprite/character/priest/effect/willdriver/floor_c.img"
        digest = hashlib.sha256(pixels.tobytes()).hexdigest()
        arguments = dict(raw_mode=3, rotation=0.0, origin=(468.0, 351.0), offset=(-1.0, 0.0))
        with patch.dict("dfo_reader.render_hints.WILLDRIVER_QUARTER_GUARDS", {entry: ((2, 1), (-1.0, 0.0), digest)}, clear=True):
            self.assertEqual(reviewed_preview_geometry(entry, 0, pixels, **arguments), "quadrants_xy")
            for changed in (dict(raw_mode=1), dict(rotation=0.1), dict(origin=(0, 0)), dict(offset=(0, 0))):
                self.assertEqual(reviewed_preview_geometry(entry, 0, pixels, **dict(arguments, **changed)), "")
            self.assertEqual(reviewed_preview_geometry(entry.replace("willdriver", "other"), 0, pixels, **arguments), "")

    def test_haptism_hint_requires_reviewed_recording_and_leaves_mode_zero_untouched(self):
        from PIL import Image
        pixels = Image.new("RGBA", (2, 1), (255, 230, 20, 255))
        entry = "sprite/character/priest/effect/haptism/wind.img"
        guard = {"size": (2, 1), "digest": hashlib.sha256(pixels.tobytes()).hexdigest(), "mode": 1,
                 "geometry": "halves_x", "conditions": (((424.0, 306.0), (-1.0, 0.0)),)}
        args = dict(raw_mode=1, rotation=0, origin=(424, 306), offset=(-1, 0),
                    recording="Priest/Haptism.rep", recording_sha256="fixture")
        with patch.dict("dfo_reader.render_hints.HAPTISM_GUARDS", {(entry, 1): guard}, clear=True), \
             patch("dfo_reader.render_hints.HAPTISM_RECORDING_SHA256", "fixture"):
            self.assertEqual(reviewed_preview_geometry(entry, 1, pixels, **args), "halves_x")
            for changed in (dict(raw_mode=0), dict(recording="Priest/Other.rep"), dict(recording_sha256="wrong")):
                self.assertEqual(reviewed_preview_geometry(entry, 1, pixels, **dict(args, **changed)), "")


class ProfileTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body

    def test_cited_profiles_do_not_turn_weapon_buff_or_dedicated_skill_into_basic_rewrite(self):
        by_id = {profile["fact_id"]: profile for profile in PROFILE_FACTS}
        for identifier in ("male-ranger-style", "female-ranger-gunblade", "blade-master-secret",
                           "spitfire-bullets", "witch-broom", "vagabond-qigong"):
            self.assertFalse(by_id[identifier]["body_animation_change_supported"], identifier)
        for identifier in ("battle-mage-basic", "ghostblade-basic", "spectre-professional", "mistress-transformation"):
            self.assertTrue(by_id[identifier]["body_animation_change_supported"], identifier)
        self.assertTrue(all(profile["ordinary_attack_playback"] == "deferred_by_user" and profile["sources"] for profile in PROFILE_FACTS))
        self.assertFalse(basic_change_evidence("public:Male Gunner|Male Ranger", "attack"))
        self.assertTrue(basic_change_evidence("public:Male Slayer|Ghostblade", "attack"))

    def test_profile_entry_is_explicit_deferred_and_does_not_enable_generic_pose_demos(self):
        self.setup_body()
        folder = self.packs / "数据列表"; folder.mkdir()
        row = {"pageid": 1262, "title": "Niu's Combat Technique", "type": "Passive", "required_level": "15",
            "url": "https://wiki.dfo-world.com/view/Niu%27s_Combat_Technique", "revid": 177319,
            "owners": [{"base": "Female Mage", "name": "Battle Mage", "family": "mage"}]}
        (folder / "公开技能目录.json").write_text(json.dumps([row]), encoding="utf-8")
        reader = ReaderService(); self.addCleanup(reader.close)
        character = next(item for item in reader.scan(self.root).characters if item.id == "public:Female Mage")
        profile = next(job for job in character.jobs if job.id.endswith("#profile:battle-mage-basic"))
        self.assertFalse(profile.basic_demos_allowed)
        self.assertEqual(profile.parent_job_id, "public:Female Mage|Battle Mage")
        entries = reader.basic_actions(character.id, profile.id)
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].basic_changed)
        self.assertFalse(entries[0].available)
        clip = reader.load_clip(character.id, profile.id, entries[0].id)
        self.assertEqual((clip.sequence_source, clip.frames), ("deferred_by_user", ()))

    def test_transform_roles_require_exact_digest_and_do_not_promote_red_eye_or_ambient_fx(self):
        avenger = replay_profile("public:Male Priest", "Priest/Awakening.rep",
            "1115d0f28eb309cad3329c783c16dcfd0a7ae3e501592981d587e53a02571fd0")
        self.assertEqual(avenger["initial_sample_index"], 79)
        self.assertEqual(set(avenger["render_roles"].values()), {"body"})
        meta = replay_profile("public:Male Priest", "Priest/Metamorphosis.rep",
            "61062f3bccdbb093490e805aaa7ac9b246ce9f26040bb0561eae4ff10fb021ba")
        self.assertFalse(meta.get("render_roles"))
        mistress = replay_profile("public:Female Priest", "ATPriest/DepravitySevenSins.rep",
            "3ddd71cf87a0611bed9d201d450b7f83c1b8871873f471f3a73acb21b87f273a")
        self.assertEqual(mistress["render_roles"]["sprite/character/priest/effect/atdemonization/temptressweapon.img"], "clothes")
        self.assertEqual(len(mistress["render_roles"]), 2)
        self.assertFalse(replay_profile("public:Female Priest", "ATPriest/DepravitySevenSins.rep", "0" * 64))


if __name__ == "__main__":
    unittest.main()
