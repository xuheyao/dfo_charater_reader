"""Wardrobe user-operation sequences and independent, lossless persistence."""
from __future__ import annotations
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from dfo_reader import wardrobe_state as ws
from dfo_reader.contracts import Wardrobe, WardrobeSlot, WardrobeItem
from dfo_reader.action_projects import LocalLibrary, LocalLibraryStore, new_action, new_outfit_preset


def wardrobe(source="source-a"):
    slots = tuple(WardrobeSlot(slot, slot, (WardrobeItem(slot + ":default", "default", "a.npk", ("a.img",)),
                  WardrobeItem(slot + ":other", "other", "a.npk", ("b.img",))), slot + ":default") for slot in ws.SLOTS)
    defaults = {slot: {"enabled": True, "item_id": None if slot == "skin" else slot + ":default"} for slot in ws.SLOTS}
    return Wardrobe("archer", slots, defaults, source_key=source)


class WardrobeStateTests(unittest.TestCase):
    def test_timestamp_presets_same_second_keep_unique_ids_and_complete_prior_state(self):
        w = wardrobe()
        state = ws.select_item(ws.new_character_state(w), "coat", "coat:other")
        state = ws.toggle_visible(state, "coat")
        state = ws.toggle_default(state, "coat", w.default_outfit["coat"])
        when = datetime(2026, 12, 2, 13, 14, 15)
        first, second = (ws.new_wardrobe_preset(state, now=when) for _ in range(2))
        self.assertEqual(first.label, "2026-12-02 13:14:15")
        self.assertEqual(first.label, second.label)
        self.assertNotEqual(first.id, second.id)
        saved = ws.SessionState().upsert_preset(first).upsert_preset(second)
        self.assertEqual(len(saved.wardrobe_presets), 2)
        self.assertEqual(saved.wardrobe_presets[0].state, state)
        self.assertTrue(saved.wardrobe_presets[0].state.slots["coat"].has_previous)

    def test_source_preload_defaults_last_first_raw_alias_and_source_isolation(self):
        session = ws.SessionState()
        preferences = ws.source_preferences(session, "source-a")
        self.assertEqual(preferences.preload_character_ids, ws.DEFAULT_PRELOAD_CHARACTERS)
        preferences = replace(preferences, last_character_id="public:Female Priest")
        available = (*ws.DEFAULT_PRELOAD_CHARACTERS, "public:Female Priest", "public:Creator")
        self.assertEqual(ws.ordered_preload(preferences, available), ("public:Female Priest", *ws.DEFAULT_PRELOAD_CHARACTERS))
        only_last = replace(preferences, preload_character_ids=())
        self.assertEqual(ws.ordered_preload(only_last, available), ("public:Female Priest",))
        session = session.upsert_source(only_last)
        self.assertEqual(ws.source_preferences(session, "source-b").preload_character_ids, ws.DEFAULT_PRELOAD_CHARACTERS)
        raw = ("archer", "atfighter", "gunner", "atgunner", "swordman")
        defaults = ws.source_preferences(session, "source-c", raw)
        self.assertEqual(defaults.preload_character_ids, raw[:4])
        self.assertEqual(ws.ordered_preload(preferences, raw), raw[:4])

    def test_old_session_without_source_preferences_loads_and_new_preferences_roundtrip(self):
        state = ws.new_character_state(wardrobe())
        session = ws.SessionState().upsert_character(state)
        raw = ws._session_dict(session)
        raw.pop("sources")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            store = ws.SessionStateStore(path)
            loaded = store.load()
            self.assertEqual(loaded, session)
            preferences = ws.SourcePreferences("source-a", (), "archer")
            store.save(loaded.upsert_source(preferences))
            self.assertEqual(ws.SessionStateStore(path).load().characters[0], state)
            self.assertEqual(ws.SessionStateStore(path).load().sources, (preferences,))

    def test_first_hide_then_double_click_restores_default_and_hidden_state(self):
        w = wardrobe()
        state = ws.new_character_state(w)
        hidden = ws.toggle_visible(state, "coat")
        self.assertFalse(hidden.slots["coat"].enabled)
        restored = ws.toggle_default(hidden, "coat", w.default_outfit["coat"])
        self.assertTrue(restored.slots["coat"].enabled)
        self.assertTrue(restored.slots["coat"].default_active)
        again = ws.toggle_default(restored, "coat", w.default_outfit["coat"])
        self.assertFalse(again.slots["coat"].enabled)
        self.assertEqual(state.slots["coat"].item_id, "coat:default")

    def test_custom_hidden_selection_default_toggle_and_new_choice_clear_stale_stash(self):
        w = wardrobe()
        state = ws.select_item(ws.new_character_state(w), "hair", "hair:other")
        state = ws.toggle_visible(state, "hair")
        state = ws.set_browse(state, "hair", 7)
        default = ws.toggle_default(state, "hair", w.default_outfit["hair"])
        self.assertEqual((default.slots["hair"].previous_item_id, default.slots["hair"].previous_enabled), ("hair:other", False))
        restored = ws.toggle_default(default, "hair", w.default_outfit["hair"])
        self.assertEqual(restored.slots["hair"].item_id, "hair:other")
        self.assertFalse(restored.slots["hair"].enabled)
        self.assertEqual(restored.slots["hair"].browse_page, 7)
        values = dict(default.slots)
        values["hair"] = replace(values["hair"], previous_item_id="missing")
        replacement = ws.select_item(replace(default, slots=values), "hair", "hair:other")
        self.assertFalse(replacement.slots["hair"].has_previous)
        self.assertIsNone(replacement.slots["hair"].previous_item_id)
        self.assertTrue(ws.restore_character_state(w, replacement).writable)

    def test_missing_source_disables_it_preserves_saved_id_and_prevents_auto_write(self):
        w = wardrobe()
        state = ws.select_item(ws.new_character_state(w), "pants", "missing-item")
        restored = ws.restore_character_state(w, state)
        self.assertFalse(restored.writable)
        self.assertFalse(restored.state.slots["pants"].enabled)
        self.assertEqual(restored.state.slots["pants"].item_id, "missing-item")
        self.assertIs(restored.saved_state, restored.saved_state)
        self.assertEqual(restored.saved_state.slots["pants"].item_id, "missing-item")
        self.assertEqual(ws.to_render_outfit(w, restored.state)["pants"], {"enabled": False, "item_id": None})
        self.assertTrue(state.slots["pants"].enabled)

    def test_source_and_character_isolation(self):
        a = ws.new_character_state(wardrobe("source-a"))
        b = ws.select_item(ws.new_character_state(wardrobe("source-b")), "coat", "coat:other")
        session = ws.SessionState().upsert_character(a).upsert_character(b)
        self.assertEqual(len(session.characters), 2)
        self.assertEqual(session.characters[0].slots["coat"].item_id, "coat:default")
        self.assertFalse(ws.restore_character_state(wardrobe("source-a"), b).writable)
        self.assertFalse(ws.restore_character_state(wardrobe(), replace(a, character_id="different")).writable)

    def test_named_preset_roundtrip_contains_stash_visibility_default_mode_page_and_source(self):
        w = wardrobe()
        state = ws.select_item(ws.new_character_state(w), "coat", "coat:other")
        state = ws.toggle_visible(state, "coat")
        state = ws.set_browse(state, "coat", 13)
        state = ws.toggle_default(state, "coat", w.default_outfit["coat"])
        preset = ws.new_wardrobe_preset(state, "saved")
        session = ws.SessionState().upsert_character(state).upsert_preset(preset)
        with tempfile.TemporaryDirectory() as folder:
            store = ws.SessionStateStore(Path(folder) / "session.json")
            store.save(session)
            loaded = ws.SessionStateStore(store.path).load()
        self.assertEqual(loaded, session)
        toggled = ws.toggle_default(loaded.wardrobe_presets[0].state, "coat", w.default_outfit["coat"])
        self.assertEqual(toggled.slots["coat"].item_id, "coat:other")
        self.assertFalse(toggled.slots["coat"].enabled)
        self.assertEqual(toggled.source_key, "source-a")

    def test_legacy_library_actions_presets_unchanged_and_custom_migration_can_restore_default(self):
        preset = new_outfit_preset("archer", "legacy", {"coat": {"enabled": False, "item_id": "coat:other"}})
        library = LocalLibrary((new_action("archer", "unchanged action"),), (preset,))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.json"
            store = LocalLibraryStore(path)
            store.save(library)
            before = path.read_bytes()
            loaded = store.load()
            migrated = ws.migrate_legacy_presets(ws.SessionState(), loaded)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(store.load(), library)
        self.assertEqual(migrated.wardrobe_presets[0].id, preset.id)
        state = migrated.wardrobe_presets[0].state
        self.assertEqual(state.source_key, "")
        self.assertFalse(state.slots["coat"].default_active)
        self.assertTrue(ws.toggle_default(state, "coat", wardrobe().default_outfit["coat"]).slots["coat"].enabled)

    def test_first_read_failure_and_conflicting_external_change_never_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.json"
            path.write_text('{"invalid":', encoding="utf-8")
            before = path.read_bytes()
            store = ws.SessionStateStore(path)
            with self.assertRaises(ws.SessionStoreError):
                store.load()
            with self.assertRaises(ws.SessionStoreError):
                store.save(ws.SessionState())
            self.assertEqual(path.read_bytes(), before)
            path.unlink()
            store = ws.SessionStateStore(path)
            store.load()
            ws.SessionStateStore(path).save(ws.SessionState().upsert_character(ws.new_character_state(wardrobe())))
            current = path.read_bytes()
            with self.assertRaises(ws.SessionStoreError):
                store.save(ws.SessionState())
            self.assertEqual(path.read_bytes(), current)

    def test_strict_state_rejects_clip_fields_duplicate_json_keys_and_bad_flags(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.json"
            for value in ('{"format":"dfo-reader-wardrobe-session","format":"x"}',
                          '{"format":"dfo-reader-wardrobe-session","schema_version":1,"characters":[],"wardrobe_presets":[],"duration_ms":5}'):
                path.write_text(value, encoding="utf-8")
                with self.assertRaises(ws.SessionStoreError):
                    ws.SessionStateStore(path).load()
        with self.assertRaises(ws.WardrobeStateError):
            ws.set_browse(ws.new_character_state(wardrobe()), "coat", True)


if __name__ == "__main__":
    unittest.main()
