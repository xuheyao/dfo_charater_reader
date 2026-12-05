"""Job resets use checked recorded clothing without inventing official defaults."""
from copy import deepcopy
from types import SimpleNamespace as Row
import unittest
import weakref

from dfo_reader.contracts import Job, Wardrobe, WardrobeItem, WardrobeSlot
from dfo_reader.job_outfits import (
    default_for_job, discover_job_outfits, options_for_character, recover_recorded_outfit,
)
from dfo_reader.wardrobe_state import SLOTS


CHARACTER = "public:Female Slayer"
BASE = CHARACTER + "|Female Slayer"
SPECTRE = CHARACTER + "|Spectre"
VAGABOND = CHARACTER + "|Vagabond"
JOBS = (Job(BASE, "女鬼劍士"), Job(SPECTRE, "刃影"), Job(VAGABOND, "流浪武士"))


def wardrobe():
    slots, defaults = [], {}
    for slot in SLOTS:
        directory = "sprite/character/swordman/atequipment/avatar/" + slot + "/"
        base_names = (directory + "sg_" + ("body0000.img" if slot == "skin" else slot + "0000a.img"),)
        demo_names = (directory + "sg_" + ("body0001.img" if slot == "skin" else slot + "12000a.img"),)
        if slot == "coat":
            demo_names += (directory + "sg_coat12000b.img", directory + "sg_coat12000d.img")
        items = tuple(WardrobeItem(slot + ":" + str(i), slot, slot + ".npk", paths,
                     tuple("source.npk::" + path for path in paths)) for i, paths in enumerate((base_names, demo_names)))
        slots.append(WardrobeSlot(slot, slot, items, items[0].id))
        defaults[slot] = {"enabled": slot in ("skin", "hair", "coat", "pants", "shoes"), "item_id": items[0].id}
    return Wardrobe(CHARACTER, tuple(slots), defaults, source_key="install-a")


def recording(wardrobe, *, style=1, source="/source/Blackout.rep", omit=(), extra=()):
    draws = []
    for slot in wardrobe.slots:
        if slot.id in omit:
            continue
        for path in slot.items[style].entry_names:
            draws.append(Row(image_path=path, role="body" if slot.id == "skin" else "clothes"))
    return Row(source_path=source, frames=(Row(layers=tuple(draws) + tuple(extra)),))


class JobOutfitTests(unittest.TestCase):
    def test_exact_replay_paths_recover_all_nine_items_without_changing_wardrobe(self):
        current = wardrobe()
        before = deepcopy(current)
        replay = recording(current)
        result = recover_recorded_outfit(current, SPECTRE, "刃影", (("Blackout", replay),))
        self.assertTrue(result.available)
        self.assertFalse(result.verified_official)
        self.assertEqual(result.kind, "recorded_job_outfit")
        self.assertTrue(all(result.outfit[slot] == {"enabled": True, "item_id": slot + ":1"} for slot in SLOTS))
        self.assertIn(replay.source_path, result.source_paths)
        self.assertIn("Blackout", "\n".join(result.notes))
        self.assertEqual(current, before)
        self.assertEqual(len(replay.frames[0].layers), 11)

    def test_absent_recorded_slot_is_off_instead_of_leaking_base_choice(self):
        current = wardrobe()
        result = recover_recorded_outfit(current, SPECTRE, "刃影", (("Bare", recording(current, omit=("cap",))),))
        self.assertTrue(result.available)
        self.assertEqual(result.outfit["cap"], {"enabled": False, "item_id": None})
        combined = recover_recorded_outfit(current, SPECTRE, "刃影",
            (("Full", recording(current)), ("Bare", recording(current, omit=("cap",)))))
        self.assertFalse(combined.available)
        self.assertIsNone(combined.outfit)

    def test_unknown_and_ambiguous_source_items_are_unavailable(self):
        current = wardrobe()
        missing = Row(image_path="sprite/character/other/avatar/coat/unknown.img", role="clothes")
        result = recover_recorded_outfit(current, SPECTRE, "刃影", (("Bad", recording(current, extra=(missing,))),))
        self.assertFalse(result.available)
        self.assertIsNone(result.outfit)
        skin = current.slots[0]
        duplicate = WardrobeSlot("skin", "skin", skin.items + (skin.items[1],), skin.default_item_id)
        ambiguous = Wardrobe(current.character_id, (duplicate, *current.slots[1:]), current.default_outfit, source_key=current.source_key)
        result = recover_recorded_outfit(ambiguous, SPECTRE, "刃影", (("Bad", recording(current)),))
        self.assertFalse(result.available)
        self.assertIn("多個", "\n".join(result.notes))

    def test_multiple_body_identities_and_changed_slot_do_not_choose_first(self):
        current = wardrobe()
        other_body = Row(image_path=current.slots[0].items[0].entry_names[0], role="body")
        result = recover_recorded_outfit(current, SPECTRE, "刃影", (("Two actors", recording(current, extra=(other_body,))),))
        self.assertFalse(result.available)
        other_coat = Row(image_path=current.slots[3].items[0].entry_names[0], role="clothes")
        result = recover_recorded_outfit(current, SPECTRE, "刃影", (("Changed", recording(current, extra=(other_coat,))),))
        self.assertFalse(result.available)
        self.assertIn("不同款式", "\n".join(result.notes))

    def test_list_is_base_zero_then_real_jobs_and_can_be_modified_without_mutation(self):
        current = wardrobe()
        reference = recover_recorded_outfit(current, SPECTRE, "刃影", (("Blackout", recording(current)),))
        jobs = JOBS + (Job(CHARACTER + "#recordings", "錄製"), Job("virtual", "覺醒", parent_job_id=SPECTRE, variant_kind="transform"))
        rows = options_for_character(current, jobs, references=(reference,))
        self.assertEqual([row.job_id for row in rows], [BASE, SPECTRE, VAGABOND])
        self.assertEqual([row.sort_index for row in rows], [0, 1, 2])
        self.assertEqual(rows[0].kind, "base_source_outfit")
        self.assertTrue(rows[1].available)
        self.assertFalse(rows[2].available)
        rows[1].outfit["hair"]["enabled"] = False
        self.assertTrue(reference.outfit["hair"]["enabled"])
        self.assertTrue(current.default_outfit["hair"]["enabled"])

    def test_current_job_default_and_unknown_fallback_have_distinct_identity(self):
        current = wardrobe()
        reference = recover_recorded_outfit(current, SPECTRE, "刃影", (("Blackout", recording(current)),))
        current_job = default_for_job(current, JOBS, SPECTRE, references=(reference,))
        self.assertEqual(current_job.outfit["coat"]["item_id"], "coat:1")
        self.assertEqual(current_job.job_id, SPECTRE)
        fallback = default_for_job(current, JOBS, VAGABOND, references=(reference,))
        self.assertEqual(fallback.job_id, VAGABOND)
        self.assertEqual(fallback.kind, "base_outfit_fallback")
        self.assertFalse(fallback.verified_official)
        self.assertIn("待核實", fallback.label)
        self.assertEqual(default_for_job(current, JOBS, BASE).kind, "base_source_outfit")
        other_install = Wardrobe(current.character_id, current.slots, current.default_outfit, source_key="install-b")
        self.assertEqual(default_for_job(other_install, JOBS, SPECTRE, references=(reference,)).kind, "base_outfit_fallback")

    def catalog(self, current, recordings):
        skills = tuple(Row(name=name, source_path="public.json", source_url="https://wiki.dfo.world/view/" + name)
                       for name, _, _ in recordings)
        character = Row(id=current.character_id)
        public_job = Row(id=SPECTRE, source_path="classes.json")
        refs = {name: Row(path="/source/" + name + ".rep", relative_path="AtSwordman/" + name + ".rep", match_kind=kind)
                for name, _, kind in recordings}
        catalog = Row(characters=lambda: (character,), jobs=lambda c: (public_job,),
                      skills=lambda c, j: skills, replay_candidates=lambda s, c: (refs[s.name],))
        table = {refs[name].path: replay for name, replay, _ in recordings}
        calls = []
        def load(path):
            calls.append(path)
            value = table[path]
            if isinstance(value, Exception):
                raise value
            return value
        return catalog, load, calls

    def test_discovery_merges_agreeing_sources_and_skips_unreviewed_and_vp(self):
        current = wardrobe()
        records = (("Blackout", recording(current), "same-owner-exact-filename"),
                   ("Catharsis", recording(current, source="/source/Catharsis.rep"), "same-owner-exact-filename"),
                   ("Blackout_VP1", ValueError("unsupported"), "same-owner-exact-filename"),
                   ("Plural", ValueError("must not load"), "same-owner-singular-name-candidate"))
        catalog, load, calls = self.catalog(current, records)
        rows = discover_job_outfits(current, JOBS, SPECTRE, catalog, replay_loader=load)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].available)
        self.assertEqual(len(calls), 2)
        self.assertIn("Catharsis", "\n".join(rows[0].notes))
        self.assertEqual(default_for_job(current, JOBS, SPECTRE, references=rows).kind, "recorded_job_outfit")

    def test_disagreement_retains_named_variants_and_reset_falls_back(self):
        current = wardrobe()
        records = (("Blackout", recording(current), "same-owner-exact-filename"),
                   ("Old", recording(current, style=0), "same-owner-exact-filename"))
        catalog, load, _ = self.catalog(current, records)
        rows = discover_job_outfits(current, JOBS, SPECTRE, catalog, replay_loader=load)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row.available for row in rows))
        self.assertIn("Blackout", rows[0].label)
        self.assertIn("Old", rows[1].label)
        self.assertEqual(default_for_job(current, JOBS, SPECTRE, references=rows).kind, "base_outfit_fallback")

    def test_bounded_loading_and_unsupported_diagnostic_do_not_claim_missing_clothes(self):
        current = wardrobe()
        records = tuple((name, ValueError("missing command ID 7") if name == "A" else recording(current), "same-owner-exact-filename")
                        for name in ("A", "B", "C"))
        catalog, load, calls = self.catalog(current, records)
        rows = discover_job_outfits(current, JOBS, SPECTRE, catalog, replay_loader=load, max_recordings=2)
        self.assertEqual(len(calls), 2)
        self.assertTrue(rows[0].available)
        self.assertIn("非衣物缺少", "\n".join(rows[0].notes))
        self.assertIn("2/3", "\n".join(rows[0].notes))

    def test_no_public_membership_does_not_invent_recording_job_relationship(self):
        current = wardrobe()
        rows = discover_job_outfits(current, JOBS, SPECTRE, None)
        self.assertFalse(rows[0].available)
        self.assertIsNone(rows[0].outfit)
        with self.assertRaises(ValueError):
            discover_job_outfits(current, JOBS, "another-character|Spectre", None)

    def test_decoded_recording_is_released_before_next_load_including_rejected_outfit(self):
        current = wardrobe()
        records = (("A", None, "same-owner-exact-filename"), ("B", None, "same-owner-exact-filename"))
        catalog, _, _ = self.catalog(current, records)
        class Replay:
            pass
        for invalid_first in (False, True):
            prior, calls = [], []
            def load(path):
                if prior:
                    self.assertIsNone(prior[-1](), "Previous decoded REP remained live during the next allocation")
                value = Replay()
                value.source_path = path
                fixture = recording(current)
                value.frames = () if invalid_first and not calls else fixture.frames
                prior.append(weakref.ref(value))
                calls.append(path)
                return value
            rows = discover_job_outfits(current, JOBS, SPECTRE, catalog, replay_loader=load)
            self.assertTrue(rows[0].available)
            self.assertEqual(len(calls), 2)
            self.assertIsNone(prior[-1]())


if __name__ == "__main__":
    unittest.main()
