"""Strict skill source availability, fallback selection and FX provenance."""
from __future__ import annotations
from dataclasses import replace
import unittest
from unittest.mock import patch
from tests import test_service as fixtures
from dfo_reader.contracts import Clip, Frame, Layer
from dfo_reader.service import ReaderError, ReaderService


class SkillSourceTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    _public_replay = fixtures.ServiceTests._public_replay
    _mock_replay = fixtures.ServiceTests._mock_replay

    def test_skill_default_uses_supported_source_but_explicit_variant_never_switches(self):
        from dfo_reader.skill_replay import ReplayFormatError
        path = self._public_replay()
        (path.parent / "TestSkill_VP1.rep").write_bytes(b"alternate independent source")
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        job = character.jobs[0]
        pending = reader.skill_actions(character.id, job.id, verify=False)[0]
        self.assertEqual((pending.playback_status, pending.source_count), ("recording_pending", 2))
        def load(path_value):
            if str(path_value).endswith("_VP1.rep"):
                return self._mock_replay()
            raise ReplayFormatError("fixture unsupported base format")
        with patch("dfo_reader.skill_replay.load_replay", side_effect=load):
            verified = reader.skill_actions(character.id, job.id)[0]
            clip = reader.load_clip(character.id, job.id, verified.id)
            self.assertEqual(verified.playback_status, "playable_recording")
            self.assertTrue(clip.frames)
            self.assertIn("TestSkill_VP1.rep", clip.selected_variant)
            bad = next(choice for choice in clip.variants if not choice.id.endswith("_VP1.rep"))
            self.assertFalse(bad.available)
            self.assertEqual(bad.status, "recording_unsupported")
            failed = reader.load_clip(character.id, job.id, bad.id)
            self.assertEqual(failed.frames, ())
            self.assertTrue(any("fixture unsupported base format" in note for note in failed.notes))
        self.assertIsNone(clip.duration_ms)
        self.assertTrue(all(frame.duration_ms is None for frame in clip.frames))

    def test_metadata_and_image_candidates_are_not_reported_as_playable_recordings(self):
        path = self._public_replay()
        path.unlink()
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        action = reader.skill_actions(character.id, character.jobs[0].id)[0]
        self.assertEqual(action.playback_status, "metadata_only")
        self.assertFalse(action.available)
        clip = reader.load_clip(character.id, character.jobs[0].id, action.id)
        self.assertEqual(clip.sequence_source, "metadata_only")
        self.assertEqual(clip.frames, ())

    def test_job_ownership_is_enforced_before_loading_a_skill(self):
        self._public_replay()
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        with self.assertRaisesRegex(ReaderError, "職業"):
            reader.load_clip(character.id, "another-character-job", "public-skill:Male Slayer:44")
        with self.assertRaises(ReaderError):
            reader.skill_actions(character.id, "another-character-job")

    def test_effect_index_contains_only_actual_effect_layers_and_original_indices(self):
        layers = (Layer("fx", None, kind="effects", source="C:/packs/fx.npk::sprite/fx/spark.img#IMG7;REP=x"),
                  Layer("body", None, source="C:/packs/body.npk::sprite/body.img#IMG3"))
        clip = Clip("source", (Frame(None, 0, layers), Frame(None, 1, (replace(layers[0], source=layers[0].source.replace("IMG7", "IMG2")),))),
                    sequence_source="client_replay")
        reference, = ReaderService().effect_index(clip)
        self.assertEqual(reference.id, "fx.npk::sprite/fx/spark.img")
        self.assertEqual(reference.image_indices, (2, 7))
        self.assertEqual(reference.sample_count, 2)
        self.assertEqual(reference.source_kind, "recorded_draw")
        self.assertIsNone(reference.native_duration_ms)
        candidate, = ReaderService().effect_index(replace(clip, sequence_source="candidate_image_sheet"))
        self.assertEqual(candidate.source_kind, "candidate_table")


if __name__ == "__main__":
    unittest.main()
