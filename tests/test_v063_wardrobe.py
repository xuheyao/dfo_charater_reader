"""Held native garment frames may pair only with exact original-IMG evidence."""
from dataclasses import asdict, replace
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from tests.test_v06_backend import BODY, COAT, draw, recording
from dfo_reader.avatar_frames import native_frame_equivalence
from dfo_reader.npk import NpkArchive
from dfo_reader.replay_outfit import OverlayComponent, plan_overlay
from dfo_reader.service import ReaderError, ReaderService


class ExactActorPairTests(unittest.TestCase):
    def plan(self, replay, match=None):
        return plan_overlay(replay, BODY.rsplit("/", 1)[0], apply=True,
            components=(OverlayComponent("coat", COAT.replace("0000", "0001"), "coat"),),
            enabled_slots=("coat",), match_avatar=match)

    def test_held_index_requires_explicit_proof_and_preserves_original_samples(self):
        body, coat = draw(index=1), draw(COAT, role="clothes", index=0)
        raw = recording(body, coat)
        before = asdict(raw)
        self.assertEqual(self.plan(raw).uncovered_samples, (0,))
        observed = []
        result = self.plan(raw, lambda old, actor: observed.append((old, actor)) or True)
        self.assertEqual(result.uncovered_samples, ())
        self.assertEqual(result.applied_samples, (0,))
        self.assertEqual(observed, [(coat, body)])
        self.assertEqual(result.frames[0][0].source.image_index, 1)
        self.assertEqual(asdict(raw), before)

    def test_exact_multi_body_pairing_is_retained_but_fallback_ambiguity_is_rejected(self):
        first, second = draw(index=1), draw(index=2)
        exact = recording(first, draw(COAT, role="clothes", index=1), second, draw(COAT, role="clothes", index=2))
        with patch("builtins.print"):
            result = self.plan(exact, lambda *args: self.fail("exact keys need no fallback"))
        self.assertEqual(result.uncovered_samples, ())
        self.assertEqual([value.source.image_index for value in result.frames[0] if value.archive_id], [1, 2])
        ambiguous = recording(first, second, draw(COAT, role="clothes", index=0))
        result = self.plan(ambiguous, lambda *args: self.fail("ambiguous fallback must never be consulted"))
        self.assertEqual(result.uncovered_samples, (0,))

    def test_matching_pivot_with_different_raw_origin_is_not_an_alias_proof(self):
        body = draw(index=1)
        coat = draw(COAT, role="clothes", index=0, x=21, origin_x=4)
        self.assertEqual(body.x + body.origin_x, coat.x + coat.origin_x)
        result = self.plan(recording(body, coat), lambda *args: self.fail("raw coordinates differ"))
        self.assertEqual(result.uncovered_samples, (0,))

    def test_state_scale_color_and_shader_differences_never_reach_fallback(self):
        for changes in ({"x": 21}, {"scale_x": 1}, {"rgba": (255, 255, 255, 100)},
                        {"state_pushes": ()}, {"shader": b"different"}, {"flags": (0, 0, 0)}):
            with self.subTest(changes=changes):
                result = self.plan(recording(draw(index=1), draw(COAT, role="clothes", index=0, **changes)),
                    lambda *args: self.fail("non-index actor state differs"))
                self.assertEqual(result.uncovered_samples, (0,))


class HeldNativeServiceTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    _public_replay = fixtures.ServiceTests._public_replay
    _mock_replay = fixtures.ServiceTests._mock_replay

    def source(self, identical=True):
        self._public_replay()
        colors = ((255, 0, 0, 255), (255, 0, 0, 255) if identical else (0, 255, 0, 255), (0, 0, 255, 255))
        coat_pack = fixtures.SKIN.replace("skin.npk", "coat.npk")
        new = COAT.replace("0000", "0001")
        self.write_pack(coat_pack, [(COAT, fixtures.image(colors=colors)), (new, fixtures.image(x=6))])
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        raw = self._mock_replay()
        raw = replace(raw, frames=tuple(replace(frame, layers=(replace(frame.layers[0], image_index=1),
            replace(frame.layers[0], image_path=COAT, image_index=0, role="clothes"))) for frame in raw.frames), strings=(BODY, COAT))
        with patch("dfo_reader.skill_replay.load_replay", return_value=raw):
            clip = reader.load_clip(character.id, character.jobs[0].id, "public-skill:Male Slayer:44")
        slot = next(slot for slot in reader.wardrobe(character.id).slots if slot.id == "coat")
        item = next(item for item in slot.items if "0001" in item.id)
        return reader, character, clip, raw, {"coat": {"item_id": item.id}}

    def test_exact_duplicate_encoded_frames_are_proof_without_texture_decode(self):
        self.setup_body()
        pack = self.write_pack("duplicate.npk", [("sprite/a.img", fixtures.image(colors=((1, 2, 3, 255),) * 2 + ((3, 2, 1, 255),)))])
        with NpkArchive(pack) as archive:
            entry = archive.entry("sprite/a.img")
            image = archive.image(entry)
            with patch.object(image, "get_frame", side_effect=AssertionError("proof is metadata + exact source bytes")):
                read = lambda offset, length: archive.read_range(entry, offset, length)
                self.assertEqual(native_frame_equivalence(image, 0, 1, read), "identical_encoded_native_frames")
                self.assertEqual(native_frame_equivalence(image, 0, 2, read), "")
                self.assertEqual(native_frame_equivalence(image, 0, 3, read), "")
            image.clear_cache()

    def test_held_component_with_exact_proof_gets_new_coat_on_every_source_sample(self):
        reader, character, clip, raw, outfit = self.source()
        self.assertTrue(clip.can_override_outfit)
        before = asdict(raw)
        result = reader.apply_recording_outfit(character.id, clip, outfit)
        self.assertEqual(result.outfit_status, "render_overlay")
        self.assertEqual(result._outfit_coverage["applied_samples"], (0, 1))
        self.assertEqual(result._outfit_coverage["uncovered_samples"], ())
        self.assertEqual(len(result._outfit_coverage["native_component_pair_proofs"]), 1)
        for old, new in zip(clip.frames, result.frames):
            self.assertEqual((new.source_tick, new.image_index, new.duration_ms, new.preview_duration_ms),
                             (old.source_tick, old.image_index, old.duration_ms, old.preview_duration_ms))
            coat = next(layer for layer in new.layers if layer.kind == "clothes" and "/coat/" in layer.source)
            self.assertIn("coat0001a.img#IMG1", coat.source)
            self.assertIn("original_component_index_proofs", coat.source)
            self.assertEqual(old.layers[1].source.split("#IMG")[1].split(";")[0], "0")
        self.assertEqual(asdict(raw), before)
        self.assertFalse(any("保留原錄製外觀" in note for note in result.outfit_diagnostics))

    def test_same_selected_native_garment_keeps_its_recorded_index_and_layer_object(self):
        reader, character, clip, raw, outfit = self.source()
        result = reader.apply_recording_outfit(character.id, clip, None)
        for old, new in zip(clip.frames, result.frames):
            recorded = old.layers[1]
            retained = next(layer for layer in new.layers if layer.source == recorded.source)
            self.assertIs(retained, recorded)
            self.assertIn("#IMG0;REP=", retained.source)
        self.assertEqual([frame.image_index for frame in result.frames], [1, 1])

    def test_different_native_payload_stays_explicitly_uncovered(self):
        reader, character, clip, raw, outfit = self.source(identical=False)
        result = reader.apply_recording_outfit(character.id, clip, outfit)
        self.assertEqual(result.outfit_status, "partial_overlay")
        self.assertEqual(result._outfit_coverage["uncovered_samples"], (0, 1))
        self.assertEqual(result._outfit_coverage["native_component_pair_proofs"], ())
        self.assertTrue(all(old.layers == new.layers for old, new in zip(clip.frames, result.frames)))

    def test_native_pair_proof_budget_denial_preserves_current_clip(self):
        from dfo_reader.resource_budget import ResourceBudget
        reader, character, clip, raw, outfit = self.source()
        before = tuple(frame.layers for frame in clip.frames)
        with ResourceBudget(self.root / "runtime") as budget:
            reader._resource_budget = budget
            original = budget.try_reserve
            def deny_proof(amount, *, purpose=""):
                return None if purpose == "native avatar held-frame proof" else original(amount, purpose=purpose)
            with patch.object(budget, "try_reserve", side_effect=deny_proof):
                with self.assertRaisesRegex(ReaderError, "原服裝索引核對空間"):
                    reader.apply_recording_outfit(character.id, clip, outfit)
            self.assertEqual(tuple(frame.layers for frame in clip.frames), before)
            self.assertEqual(budget.status()["reserved_bytes"], 0)
            reader._resource_budget = None


if __name__ == "__main__":
    unittest.main()
