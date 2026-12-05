"""Explicit local icon/index evidence and independent ACT/OBJ inspection."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sqlite3
import json
import struct
import tempfile
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from dfo_reader.catalog import Catalog
from dfo_reader.local_index import LocalAssetIndex, read_skill_metadata, walk_skill_references
from dfo_reader.npk import NpkArchive
from dfo_reader.pvf import DirectorySource, ScriptFormatError, token_sections
from dfo_reader.service import ReaderError, ReaderService


ICON = "sprite/character/swordman/effect/local_icon.img"
PACK = "a_real_container_with_unrelated_name.npk"


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def metadata(self, text):
        path = self.root / "test.skl"
        path.write_text(text, encoding="utf-8")
        source = DirectorySource(self.root)
        return read_skill_metadata(source, "test.skl", token_sections(source.tokens("test.skl")))

    def test_icon_exact_index_and_raw_source_hash_are_retained(self):
        icon, level, fields, diagnostics = self.metadata("[icon] `character/swordman/effect/local_icon.img` 271\n[required level] 35\n[need sp] 30\n")
        self.assertEqual((icon.image_path, icon.image_index, icon.section), (ICON.removeprefix("sprite/"), 271, "icon"))
        self.assertEqual(icon.source_sha256, sha256((self.root / "test.skl").read_bytes()).hexdigest())
        self.assertEqual((level, fields["need sp"], diagnostics), (35, (30,), ()))

    def test_invalid_or_ambiguous_icon_fields_never_select_a_neighbour(self):
        for field in ("`icon.img`", "`icon.img` -1", "`icon.img` 1.5", "`icon.png` 1", "`../outside.img` 1",
                      "`C:/outside.img` 1", "`icon.img` 1 2", "`one.img` 1\n[icon] `two.img` 2"):
            with self.subTest(field=field):
                icon, _, _, diagnostics = self.metadata("[icon] " + field)
                self.assertIsNone(icon)
                self.assertTrue(diagnostics)

    def test_missing_or_compound_learning_level_stays_unknown(self):
        for values in ("", "20 40", "20.0", "-1", "1000", "`twenty`"):
            self.assertIsNone(self.metadata("[required level] " + values)[1])
        self.assertIsNone(self.metadata("[required level] 20\n[required level] 40")[1])

    def test_extracted_decrypted_binary_tokens_use_original_string_table(self):
        strings = ["[icon]", ICON, "[required level]"]
        raw = [value.encode() for value in strings]
        start, offsets = 4 * (len(raw) + 1), []
        for value in raw:
            offsets.append(start)
            start += len(value)
        offsets.append(start)
        (self.root / "stringtable.bin").write_bytes(struct.pack("<I", len(raw)) + struct.pack("<4I", *offsets) + b"".join(raw))
        data = b"\xb0\xd0" + b"".join(struct.pack("<Bi", *value) for value in ((5, 0), (7, 1), (2, 2), (5, 2), (2, 60)))
        (self.root / "binary.skl").write_bytes(data)
        source = DirectorySource(self.root)
        icon, level, _, _ = read_skill_metadata(source, "binary.skl", token_sections(source.tokens("binary.skl")))
        self.assertEqual((icon.image_path, icon.image_index, level), (ICON, 2, 60))
        self.assertEqual(source.get_bytes("binary.skl"), data)

    def test_binary_without_valid_original_string_table_is_explicitly_unavailable(self):
        (self.root / "binary.skl").write_bytes(b"\xb0\xd0" + struct.pack("<Bi", 5, 0))
        with self.assertRaisesRegex(ScriptFormatError, "stringtable"):
            DirectorySource(self.root).tokens("binary.skl")
        (self.root / "stringtable.bin").write_bytes(struct.pack("<II", 100, 0))
        with self.assertRaisesRegex(ScriptFormatError, "offset"):
            DirectorySource(self.root).tokens("binary.skl")

    def test_reference_graph_keeps_base_sub_branches_and_cycles_without_execution(self):
        files = {"skill.skl": "[action] `a.act`\n[script] `runtime.nut`",
                 "a.act": "[base ani] `base.ani`\n[sub ani] `b.obj` `branch.ani`\n[offset] 99 -41",
                 "b.obj": "[animation] `other.ani`\n[action] `a.act`",
                 "runtime.nut": '`unreachable.ani`', "base.ani": "", "branch.ani": "", "other.ani": ""}
        for name, value in files.items():
            (self.root / name).write_text(value, encoding="utf-8")
        source = DirectorySource(self.root)
        refs, notes = walk_skill_references(source, "skill.skl")
        self.assertEqual([ref.resolved_path for ref in refs if ref.kind == "act_ani"], ["base.ani", "branch.ani", "other.ani"])
        self.assertTrue(any(ref.section == "base ani" and ref.source_path == "a.act" for ref in refs))
        self.assertFalse(any("unreachable" in ref.raw_reference for ref in refs))
        self.assertEqual(notes, ())
        _, notes = walk_skill_references(source, "skill.skl", max_files=1)
        self.assertTrue(any("1" in note for note in notes))
        refs, notes = walk_skill_references(source, "skill.skl", max_references=2)
        self.assertEqual(len(refs), 2)
        self.assertTrue(notes)


class IndexTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack

    def test_database_candidates_are_verified_and_positive_match_avoids_fallback(self):
        actual = self.write_pack(PACK, [(ICON, fixtures.image())])
        unrelated = self.write_pack("sprite_character_swordman_effect.npk", [("sprite/other.img", fixtures.image())])
        folder = self.packs / "数据列表"
        folder.mkdir()
        db = folder / "DFO资源关系.sqlite"
        connection = sqlite3.connect(db)
        try:
            connection.executescript("CREATE TABLE packages(id INTEGER,filename TEXT); CREATE TABLE assets(package_id INTEGER,path TEXT);")
            connection.execute("INSERT INTO packages VALUES(1,?)", (PACK,))
            connection.execute("INSERT INTO assets VALUES(1,?)", (ICON,))
            connection.commit()
        finally:
            connection.close()
        calls = []
        files = {PACK: actual, unrelated.name: unrelated}
        def open_archive(name):
            calls.append(name)
            return NpkArchive(files[name])
        index = LocalAssetIndex(self.root, files, open_archive)
        self.assertEqual(index.locations((ICON,)), ((PACK, ICON),))
        self.assertEqual(calls, [PACK])
        self.assertEqual(index.locations((ICON,)), ((PACK, ICON),))
        self.assertEqual(calls, [PACK])
        # No leaked SQLite handle remains after the read-only candidate query.
        renamed = db.with_suffix(".renamed")
        db.rename(renamed)
        renamed.rename(db)

    def test_fallback_is_bounded_and_never_manufactures_archive_names(self):
        calls = []
        def open_archive(name):
            calls.append(name)
            raise OSError("not found")
        files = {f"sprite_character_swordman_effect_{number:03d}.npk": Path(str(number)) for number in range(100)}
        index = LocalAssetIndex(self.root, files, open_archive, max_fallback_archives=7)
        self.assertEqual(index.locations((ICON,)), ())
        self.assertEqual(len(calls), 7)
        self.assertTrue(all(name in files for name in calls))


class LocalServiceTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    source = fixtures.ServiceTests.source
    _public_replay = fixtures.ServiceTests._public_replay

    def local_reader(self, index=2, *, extra="", name=PACK, icon=ICON.removeprefix("sprite/")):
        self.setup_body()
        self.write_pack(name, [(ICON, fixtures.image())])
        scripts = self.source()
        path = scripts / "skill/swordman/direct.skl"
        path.write_text("[name] `Local skill`\n[type] `[passive]`\n[required level] 35\n[icon] `" + icon + "` " + str(index) + "\n" + extra, encoding="utf-8")
        reader = ReaderService()
        self.addCleanup(reader.close)
        reader.set_scripts_root(scripts)
        character = reader.scan(self.root).characters[0]
        return reader, character, scripts, "skill:skill/swordman/direct.skl"

    def test_local_script_icon_keeps_native_pixels_index_source_and_learning_fields(self):
        reader, character, _, action = self.local_reader()
        with patch("dfo_reader.wiki_icons.reference_icon", side_effect=AssertionError("network prerequisite")), \
             patch("dfo_reader.wiki_icons.prepare_references", side_effect=AssertionError("no Wiki for local route")):
            self.assertEqual(reader.prepare_skill_icons(character.id, (action,)), ())
            cell = reader.skill_icon(character.id, action)
            tree = reader.skill_tree(character.id, character.jobs[0].id)
        self.assertEqual((cell.status, cell.icon_kind, cell.image_index), ("ok", "local_script_icon", 2))
        self.assertEqual((cell.thumbnail.size, cell.thumbnail.getpixel((4, 6))), ((10, 10), (0, 0, 255, 255)))
        self.assertTrue(any("direct.skl" in source for source in cell.source_paths))
        self.assertTrue(any(PACK in source and "#IMG2" in source for source in cell.source_paths))
        node = next(node for node in tree.nodes if node.id == action)
        self.assertEqual((node.required_level, node.skill_type, node.group_id), (35, "passive", "passive"))
        self.assertEqual(node.icon_ref.pixel_sha256, sha256(cell.thumbnail.tobytes()).hexdigest())
        self.assertFalse(tree.native_layout_verified)
        self.assertEqual((node.source_row, node.source_column, node.prerequisites), (None, None, ()))
        self.assertEqual(tree.layout_source, "local_script_level_reconstruction")

    def test_out_of_bounds_native_index_is_retained_without_clamping(self):
        reader, character, _, action = self.local_reader(index=9)
        cell = reader.skill_icon(character.id, action)
        self.assertEqual((cell.status, cell.image_index), ("unavailable", 9))
        self.assertIsNone(cell.thumbnail)
        self.assertTrue(any("0–2" in note for note in cell.notes))

    def test_ambiguous_archives_or_duplicate_table_entries_do_not_first_win(self):
        for duplicate_inside in (False, True):
            with self.subTest(duplicate_inside=duplicate_inside):
                reader, character, _, action = self.local_reader()
                if duplicate_inside:
                    self.write_pack(PACK, [(ICON, fixtures.image()), (ICON.upper(), fixtures.image(x=5))])
                else:
                    self.write_pack("second_container.npk", [(ICON, fixtures.image(x=5))])
                reader.scan(self.root)
                cell = reader.skill_icon(character.id, action)
                self.assertEqual(cell.status, "unavailable")
                self.assertIsNone(cell.thumbnail)
                self.assertTrue(any("多" in note or "唯一" in note for note in cell.notes))
                if not duplicate_inside:
                    (self.packs / "second_container.npk").unlink()

    def test_script_change_invalidates_prior_native_binding_and_thumbnail(self):
        reader, character, scripts, action = self.local_reader()
        original = reader.skill_icon(character.id, action)
        self.assertEqual(original.status, "ok")
        path = scripts / "skill/swordman/direct.skl"
        path.write_text(path.read_text(encoding="utf-8").replace(" 2", " 0"), encoding="utf-8")
        changed = reader.skill_icon(character.id, action)
        self.assertEqual((changed.status, changed.image_index), ("unavailable", 2))
        self.assertTrue(any("已變更" in note for note in changed.notes))

    def test_local_pixel_cache_returns_copies(self):
        reader, character, _, action = self.local_reader()
        first = reader.skill_icon(character.id, action)
        first.thumbnail.putpixel((4, 6), (1, 2, 3, 4))
        second = reader.skill_icon(character.id, action)
        self.assertEqual(second.thumbnail.getpixel((4, 6)), (0, 0, 255, 255))

    def test_atlas_has_actual_bounds_original_canvas_and_unassigned_source_evidence(self):
        reader, character, _, _ = self.local_reader()
        table, = reader.local_skill_icon_atlases(character.id)
        self.assertEqual((table.id, table.frame_count), (PACK + "::" + ICON, 3))
        page = reader.local_skill_icon_page(character.id, table.id, page=1, page_size=2)
        self.assertEqual((page.total_items, page.total_pages, len(page.items)), (3, 2, 1))
        cell = page.items[0]
        self.assertEqual((cell.image_index, cell.label, cell.icon_kind), (2, "IMG 2", "local_icon_atlas"))
        self.assertEqual(cell.thumbnail.size, (10, 10))
        self.assertTrue(any("尚未對應技能" in note for note in cell.notes))
        self.assertTrue(cell.source_paths[0].endswith(ICON + "#IMG2"))
        for kwargs in ({"page": 2, "page_size": 2}, {"page": -1}, {"page_size": 65}, {"page_size": True}):
            with self.assertRaises(ReaderError):
                reader.local_skill_icon_page(character.id, table.id, **kwargs)
        with self.assertRaises(ReaderError):
            reader.local_skill_icon_page(character.id, "unknown::icon.img")

    def test_unreadable_atlas_cell_retains_index_and_neighbour_positions(self):
        reader, character, _, _ = self.local_reader()
        table, = reader.local_skill_icon_atlases(character.id)
        original = reader._original_icon_pixels
        def read(image, index):
            if index == 1:
                raise ReaderError("fixture undecodable")
            return original(image, index)
        with patch.object(reader, "_original_icon_pixels", side_effect=read):
            page = reader.local_skill_icon_page(character.id, table.id)
        self.assertEqual([cell.image_index for cell in page.items], [0, 1, 2])
        self.assertEqual([cell.status for cell in page.items], ["ok", "unavailable", "ok"])

    def test_local_metadata_only_route_can_prepare_without_wiki(self):
        reader, character, _, _ = self.local_reader()
        with patch("dfo_reader.wiki_icons.prepare_references", side_effect=AssertionError("must stay local")):
            self.assertEqual(reader.prepare_skill_icons(character.id, ("skill:skill/swordman/dynamic.skl",)), ())
        with self.assertRaises(ReaderError):
            reader.prepare_skill_icons(character.id, ("ani:character/swordman/swordman.chr#stand animation:0",))

    def test_public_fallback_and_preparation_explicitly_disable_network(self):
        self._public_replay()
        path = self.packs / "数据列表/公开技能目录.json"
        rows = json.loads(path.read_text(encoding="utf-8"))
        rows[0]["url"] = "https://wiki.dfo.world/view/Test_Skill"
        path.write_text(json.dumps(rows), encoding="utf-8")
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        from dfo_reader.contracts import ThumbnailCell
        with patch("dfo_reader.wiki_icons.prepare_references", return_value=()) as prepare, \
             patch("dfo_reader.wiki_icons.reference_icon", return_value=ThumbnailCell("x", "x", status="unavailable")) as icon:
            reader.prepare_skill_icons(character.id, ("public-skill:Male Slayer:44",))
            reader.skill_icon(character.id, "public-skill:Male Slayer:44")
        self.assertIs(prepare.call_args.kwargs["allow_network"], False)
        self.assertIs(icon.call_args.kwargs["allow_network"], False)

    def act_reader(self, *, mixed=False):
        direct = "[animation] `character/swordman/animation/second.ani`\n" if mixed else ""
        reader, character, scripts, action = self.local_reader(extra=direct + "[action] `a.act`\n")
        (scripts / "skill/swordman/a.act").write_text("[base ani] `character/swordman/animation/stand.ani`\n[sub ani] `character/swordman/animation/second.ani`\n[offset] 77 -99", encoding="utf-8")
        ani = scripts / "character/swordman/animation/stand.ani"
        ani.write_text("[FRAME MAX] 2\n[FRAME000]\n[IMAGE] `" + fixtures.IMG + "` 2\n[DELAY] 0\n[FRAME001]\n[IMAGE] `" + fixtures.IMG + "` 0\n", encoding="utf-8")
        # Read again after adding source references; the original catalog stays immutable.
        character = reader.scan(self.root).characters[0]
        return reader, character, action

    def test_act_references_require_explicit_choice_and_keep_intrinsic_ani_samples(self):
        reader, character, action = self.act_reader()
        job = character.jobs[0]
        default = reader.load_clip(character.id, job.id, action)
        self.assertEqual((default.frames, default.selected_variant, default.sequence_source), ((), "", "local_animation_references"))
        self.assertEqual(len(default.variants), 2)
        self.assertTrue(all(choice.kind == "animation_reference" for choice in default.variants))
        selected = reader.load_clip(character.id, job.id, default.variants[0].id)
        self.assertEqual([frame.image_index for frame in selected.frames], [2, 0])
        self.assertEqual([frame.source_index for frame in selected.frames], [0, 1])
        self.assertEqual([frame.duration_ms for frame in selected.frames], [0, None])
        self.assertIsNone(selected.duration_ms)
        self.assertTrue(any("a.act" in source for source in selected.source_paths))
        self.assertTrue(any("未套用 ACT" in note for note in selected.notes))

    def test_mixed_direct_and_indirect_references_remain_separate_choices(self):
        reader, character, action = self.act_reader(mixed=True)
        clip = reader.load_clip(character.id, character.jobs[0].id, action)
        self.assertEqual(len(clip.variants), 2)
        self.assertEqual([frame.duration_ms for frame in clip.frames], [275])
        self.assertEqual([choice.kind for choice in clip.variants], ["animation", "animation_reference"])
        self.assertTrue(clip.variants[1].label.startswith("ACT/OBJ"))
        other = reader.load_clip(character.id, character.jobs[0].id, clip.variants[1].id)
        self.assertEqual([frame.duration_ms for frame in other.frames], [0, None])


if __name__ == "__main__":
    unittest.main()
