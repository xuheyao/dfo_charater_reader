"""Local edit semantics and reference-only, failure-safe persistence."""
from __future__ import annotations

from dataclasses import asdict, replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dfo_reader.action_projects import (
    ActionProjectError, ActionSegment, LocalAction, LocalLibrary, LocalLibraryStore,
    LocalStoreError, MAX_DURATION_MS, SegmentClipboard, SourceClipRef,
    clipboard_from_json, clipboard_to_json, copy_clip_segments, copy_segments,
    delete_segments, duplicate_action, duplicate_clip, insert_pose, local_action_to_definition,
    new_action, new_outfit_preset, paste_segments, rename_action, update_segment,
    validate_action,
)
from dfo_reader.contracts import Clip, Frame, Layer


SHEET = "skin.npk::sprite/body.img"
OTHER_SHEET = "skin.npk::sprite/body-alt.img"
REF = SourceClipRef("slayer", "job", "skill", "variant")


def make_frame(index, duration=None, *, body=True, tick=None, preview=None):
    layers = (Layer("body", object(), kind="body", source=f"fixture.npk::sprite/body.img#IMG{index}"),) if body else ()
    return Frame(duration, index, layers, index if body else None, tick, preview)


class ActionEditTests(unittest.TestCase):
    def action(self):
        action = new_action("slayer", "我的動作", SHEET)
        for index, duration in ((2, 40), (4, 160), (8, 25)):
            action = insert_pose(action, SHEET, index, duration, image_count=10)
        return action

    def test_source_action_is_not_editable(self):
        with self.assertRaisesRegex(ActionProjectError, "Ctrl\\+D"):
            rename_action(Clip("系統", ()), "改名")

    def test_duplicate_local_action_keeps_original_ancestry_and_creates_owned_ids(self):
        source = Clip("來源", (make_frame(2, tick=5, preview=20),), sequence_source="client_replay")
        original = update_segment(duplicate_clip(source, REF, body_sheet_id=SHEET), 0, duration_ms=30)
        copied = duplicate_action(original)
        self.assertNotEqual(copied.id, original.id)
        self.assertNotEqual(copied.segments[0].id, original.segments[0].id)
        self.assertEqual(copied.segments[0].source_ref, REF)
        self.assertEqual(copied.segments[0].source_preview_durations_ms, (20,))
        self.assertEqual(copied.segments[0].duration_ms, 30)
        self.assertIsNone(copied.segments[0].source_duration_ms)

    def test_new_empty_action_and_manual_insert_are_authored(self):
        action = new_action("slayer", "  空白測試  ", SHEET)
        self.assertEqual((action.label, action.segments, action.duration_ms), ("空白測試", (), 0))
        result = insert_pose(action, SHEET, 9, 100, image_count=10)
        self.assertEqual(action.segments, ())
        self.assertEqual((result.segments[0].image_index, result.segments[0].duration_origin), (9, "user"))
        self.assertIsNone(result.segments[0].source_ref)
        self.assertEqual(local_action_to_definition(result)["frames"][0]["body_sheet_id"], SHEET)

    def test_copy_multi_selection_keeps_order_and_paste_only_inserts_after(self):
        original = self.action()
        clipboard = copy_segments(original, [2, 0, 2])
        result = paste_segments(original, clipboard, after_index=1, image_counts={SHEET: 10})
        self.assertEqual([segment.image_index for segment in result.segments], [2, 4, 2, 8, 8])
        self.assertEqual([segment.duration_ms for segment in result.segments], [40, 160, 40, 25, 25])
        self.assertEqual([segment.image_index for segment in original.segments], [2, 4, 8])
        self.assertEqual(len({segment.id for segment in result.segments}), 5)
        self.assertEqual(result.segments[0], original.segments[0])
        self.assertNotEqual(result.segments[2].id, original.segments[0].id)

    def test_paste_none_appends_and_minus_one_inserts_at_start(self):
        original = self.action()
        clipboard = copy_segments(original, [1])
        appended = paste_segments(original, clipboard)
        prepended = paste_segments(original, clipboard, -1)
        self.assertEqual([segment.image_index for segment in appended.segments], [2, 4, 8, 4])
        self.assertEqual([segment.image_index for segment in prepended.segments], [4, 2, 4, 8])

    def test_copy_preserves_effective_table_when_target_has_different_default(self):
        original = new_action("slayer", "原動作", SHEET)
        original = replace(original, segments=(ActionSegment("s", 2, 30),))
        clipboard = copy_segments(original, [0])
        target = new_action("slayer", "目標動作", OTHER_SHEET)
        result = paste_segments(target, clipboard, image_counts={SHEET: 10, OTHER_SHEET: 10})
        self.assertEqual(result.segments[0].body_sheet_id, SHEET)

    def test_insert_can_use_different_table_without_rejecting_existing_table(self):
        result = insert_pose(self.action(), OTHER_SHEET, 0, 100, 1, image_count=1)
        self.assertEqual([segment.body_sheet_id for segment in result.segments], [SHEET, SHEET, OTHER_SHEET, SHEET])

    def test_invalid_edits_and_cross_character_paste_leave_original_intact(self):
        original = self.action()
        snapshot = asdict(original)
        operations = (
            lambda: update_segment(original, 0, image_index=-1),
            lambda: update_segment(original, 0, image_index=True),
            lambda: update_segment(original, 0, image_index=10, image_count=10),
            lambda: update_segment(original, 0, duration_ms=-1),
            lambda: update_segment(original, 0, duration_ms=1.5),
            lambda: update_segment(original, 0, duration_ms=MAX_DURATION_MS + 1),
            lambda: paste_segments(original, copy_segments(original, [0]), 20),
            lambda: paste_segments(original, SegmentClipboard("mage", original.segments), 0),
            lambda: paste_segments(original, copy_segments(original, [0]), 0, image_counts={OTHER_SHEET: 10}),
            lambda: delete_segments(original, [0, 99]),
            lambda: copy_segments(original, []),
            lambda: rename_action(original, " \t "),
        )
        for operation in operations:
            with self.subTest(operation=operation):
                with self.assertRaises(ActionProjectError):
                    operation()
                self.assertEqual(asdict(original), snapshot)

    def test_delete_multi_selection_and_zero_duration_remain_explicit(self):
        original = self.action()
        zero = update_segment(original, 0, duration_ms=0)
        self.assertEqual(zero.segments[0].duration_ms, 0)
        result = delete_segments(zero, [2, 0])
        self.assertEqual([segment.image_index for segment in result.segments], [4])
        empty = delete_segments(result, [0])
        self.assertEqual(empty.segments, ())

    def test_ambiguous_table_is_rejected_without_guessing_archive_name(self):
        source = Clip("未確認表", (make_frame(1, 25),))
        with self.assertRaisesRegex(ActionProjectError, "身體圖片表"):
            duplicate_clip(source, REF)

    def test_native_source_durations_remain_source_until_user_changes_duration(self):
        source = Clip("ANI", (make_frame(2, 40), make_frame(4, 160)), 200)
        original = duplicate_clip(source, REF, body_sheet_id=SHEET)
        self.assertEqual([segment.duration_origin for segment in original.segments], ["source", "source"])
        changed_index = update_segment(original, 0, image_index=8, image_count=10)
        changed = update_segment(changed_index, 0, duration_ms=70)
        self.assertEqual((changed.segments[0].source_image_index, changed.segments[0].source_duration_ms), (2, 40))
        self.assertEqual((changed.segments[0].index_origin, changed.segments[0].duration_origin), ("user", "user"))
        self.assertEqual((source.frames[0].image_index, source.frames[0].duration_ms), (2, 40))
        self.assertEqual(original.segments[0].image_index, 2)
        self.assertNotIn("image", asdict(changed.segments[0]))

    def test_recorded_pose_group_retains_all_samples_unknown_duration_and_gaps(self):
        first = make_frame(3, tick=10, preview=10)
        second = make_frame(3, tick=20, preview=30)
        third = make_frame(0, body=False, tick=50, preview=15)
        terminal = make_frame(3, tick=65, preview=0)
        source = Clip("錄製", (first, second, third, terminal), timing_source="replay_preview",
                      sequence_source="client_replay", source_paths=("source.rep",))
        original = duplicate_clip(source, REF, body_sheet_id=SHEET)
        self.assertEqual(len(original.segments), 3)
        pose, gap, end = original.segments
        self.assertEqual((pose.source_first_sample, pose.source_last_sample, pose.duration_ms), (0, 1, 40))
        self.assertEqual(pose.source_indices, (3, 3))
        self.assertEqual(pose.source_ticks, (10, 20))
        self.assertEqual(pose.source_durations_ms, (None, None))
        self.assertEqual(pose.source_preview_durations_ms, (10, 30))
        self.assertIsNone(pose.source_duration_ms)
        self.assertEqual(pose.duration_origin, "preview")
        self.assertEqual((gap.image_index, gap.duration_ms, end.duration_ms), (None, 15, 0))
        changed = update_segment(original, 0, duration_ms=100)
        self.assertIsNone(changed.segments[0].source_duration_ms)
        definition = local_action_to_definition(changed)
        self.assertIsNone(definition["frames"][1]["image_index"])
        self.assertEqual(definition["frames"][0]["provenance"]["source_timing_source"], "replay_preview")
        self.assertEqual([frame.duration_ms for frame in source.frames], [None] * 4)

    def test_frame_canonical_table_overrides_clip_default(self):
        first = make_frame(2, 40)
        second = make_frame(4, 160)
        # Also works against older fixture contracts before optional fields exist.
        first.body_sheet_id = OTHER_SHEET
        source = Clip("ANI", (first, second))
        source.body_sheet_id = SHEET
        result = duplicate_clip(source, REF)
        self.assertEqual([segment.body_sheet_id for segment in result.segments], [OTHER_SHEET, SHEET])

    def test_effect_sheet_index_never_becomes_a_body_pose(self):
        source = Clip("效果", (Frame(None, 0, (Layer("fx", object(), kind="effects"),), 5),),
                      sequence_source="candidate_image_sheet", timing_source="preview_only")
        result = duplicate_clip(source, REF)
        self.assertEqual((result.segments[0].image_index, result.segments[0].duration_ms), (None, 100))

    def test_clipboard_roundtrip_and_system_selection(self):
        source = Clip("來源", (make_frame(2, 40), make_frame(4, 160)))
        clipboard = copy_clip_segments(source, REF, [1], body_sheet_id=SHEET)
        result = clipboard_from_json(clipboard_to_json(clipboard))
        self.assertEqual(result, clipboard)
        self.assertEqual(result.segments[0].source_first_sample, 1)
        target = new_action("slayer", "貼入", SHEET)
        pasted = paste_segments(target, result, image_counts={SHEET: 10})
        self.assertEqual(pasted.segments[0].source_ref, REF)

    def test_bad_clipboard_and_unknown_native_timing_are_rejected(self):
        clipboard = copy_segments(self.action(), [0])
        raw = json.loads(clipboard_to_json(clipboard))
        for change in (
            {"format": "text"}, {"schema_version": True}, {"segments": []},
            {"segments": [{**raw["segments"][0], "duration_ms": -1}]},
        ):
            with self.assertRaises(ActionProjectError):
                clipboard_from_json(json.dumps({**raw, **change}))
        with self.assertRaises(ActionProjectError):
            clipboard_from_json("not JSON")
        recorded = Clip("錄製", (make_frame(2, tick=4, preview=10),), sequence_source="client_replay")
        segment = duplicate_clip(recorded, REF, body_sheet_id=SHEET).segments[0]
        bad = replace(segment, source_duration_ms=10)
        with self.assertRaisesRegex(ActionProjectError, "未知"):
            validate_action(LocalAction("local:test", "bad", "slayer", (bad,), SHEET))


class LocalStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "local" / "library.json"

    def library(self):
        clip = Clip("來源", (make_frame(2, tick=5, preview=20),), sequence_source="client_replay")
        action = duplicate_clip(clip, REF, "我的原始動作", body_sheet_id=SHEET)
        outfit = {"hair": {"enabled": True, "item_id": "hair.npk::hair0000"},
                  "coat": {"enabled": False, "item_id": None}}
        preset = new_outfit_preset("slayer", "我的外觀", outfit)
        return LocalLibrary().upsert_action(action).upsert_preset(preset)

    def test_save_reopen_is_reference_only_and_keeps_presets(self):
        store = LocalLibraryStore(self.path)
        self.assertEqual(store.load(), LocalLibrary())
        original = self.library()
        store.save(original)
        reopened = LocalLibraryStore(self.path).load()
        self.assertEqual(reopened, original)
        text = self.path.read_text("utf-8")
        self.assertIn("我的原始動作", text)
        self.assertNotIn("layers", text)
        self.assertNotIn("pixels", text)
        self.assertIsNone(reopened.actions[0].segments[0].source_duration_ms)
        self.assertEqual(reopened.presets[0].outfit["hair"]["item_id"], "hair.npk::hair0000")
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_corrupt_library_blocks_save_and_preserves_exact_bytes(self):
        self.path.parent.mkdir()
        corrupt = b'{"schema_version":'
        self.path.write_bytes(corrupt)
        store = LocalLibraryStore(self.path)
        with self.assertRaisesRegex(LocalStoreError, "保留原檔"):
            store.load()
        with self.assertRaises(LocalStoreError):
            store.save(self.library())
        self.assertEqual(self.path.read_bytes(), corrupt)
        with self.assertRaises(LocalStoreError):
            LocalLibraryStore(self.path).save(self.library())
        self.assertEqual(self.path.read_bytes(), corrupt)

    def test_unsupported_schema_duplicate_fields_and_bad_metadata_are_reported(self):
        base = {"format": "dfo-reader-local-library", "schema_version": 1, "actions": [], "presets": []}
        self.path.parent.mkdir()
        for text in (json.dumps({**base, "schema_version": 999}),
                     json.dumps({**base, "schema_version": True}),
                     '{"format":"dfo-reader-local-library","format":"other","schema_version":1,"actions":[],"presets":[]}',
                     json.dumps({**base, "extra": "unsupported"}),
                     json.dumps({**base, "actions": [{"id": "x", "label": "bad", "character_id": "slayer", "segments": [{}]}]})):
            with self.subTest(text=text):
                self.path.write_text(text, "utf-8")
                with self.assertRaises(LocalStoreError):
                    LocalLibraryStore(self.path).load()
                self.assertEqual(self.path.read_text("utf-8"), text)

    def test_failed_atomic_replacement_preserves_old_file_and_cleans_temp(self):
        store = LocalLibraryStore(self.path)
        library = self.library()
        store.save(library)
        before = self.path.read_bytes()
        changed = library.upsert_action(rename_action(library.actions[0], "改名"))
        with patch("dfo_reader.action_projects.os.replace", side_effect=OSError("fixture denied")):
            with self.assertRaisesRegex(LocalStoreError, "未被部分覆寫"):
                store.save(changed)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_external_edit_conflict_does_not_overwrite_other_window(self):
        first = LocalLibraryStore(self.path)
        library = self.library()
        first.save(library)
        second = LocalLibraryStore(self.path)
        loaded = second.load()
        changed = library.upsert_action(rename_action(library.actions[0], "第一視窗"))
        first.save(changed)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(LocalStoreError, "另一個視窗"):
            second.save(loaded)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(second.load().actions[0].label, "第一視窗")

    def test_invalid_typed_library_cannot_replace_valid_file(self):
        store = LocalLibraryStore(self.path)
        library = self.library()
        store.save(library)
        before = self.path.read_bytes()
        action = library.actions[0]
        invalid = replace(action, segments=(replace(action.segments[0], duration_ms=-1),))
        with self.assertRaises(LocalStoreError):
            store.save(LocalLibrary((invalid,), library.presets))
        self.assertEqual(self.path.read_bytes(), before)

    def test_upsert_keeps_order_remove_and_preset_input_is_owned(self):
        first = new_action("slayer", "一", SHEET)
        second = new_action("slayer", "二", SHEET)
        library = LocalLibrary().upsert_action(first).upsert_action(second)
        renamed = library.upsert_action(rename_action(first, "新一"))
        self.assertEqual([item.label for item in renamed.actions], ["新一", "二"])
        self.assertEqual(renamed.remove_action(first.id).actions, (second,))
        outfit = {"hair": {"enabled": True, "item_id": "original"}}
        preset = new_outfit_preset("slayer", "外觀", outfit)
        stored = renamed.upsert_preset(preset)
        outfit["hair"]["item_id"] = "changed input"
        preset.outfit["hair"]["item_id"] = "changed caller object"
        self.assertEqual(stored.presets[0].outfit["hair"]["item_id"], "original")
        self.assertEqual(stored.remove_preset(preset.id).presets, ())


if __name__ == "__main__":
    unittest.main()
