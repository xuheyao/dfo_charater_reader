"""Format boundary, independent fixture, timing, and source catalog checks."""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from dfo_reader.animation import AnimationFormatError, load_animation, parse_animation, parse_binary_animation
from dfo_reader.catalog import Catalog
from dfo_reader.pvf import DirectorySource, PvfArchive, PvfFormatError, normalize_path


PROJECT = Path(__file__).resolve().parents[1]


class IndependentFixtureTests(unittest.TestCase):
    def test_mit_pvf_fixture_decrypts_known_contents_without_writing(self):
        path = PROJECT / "research/pvf_fixture.pvf"
        before = hashlib.sha256(path.read_bytes()).digest()
        archive = PvfArchive(path)
        self.assertEqual(archive.version, 1)
        self.assertEqual(len(archive.paths()), 4)
        self.assertEqual(archive.get_bytes("TEST\\HELLO.TXT"), b"Hello, PVF!")
        self.assertEqual(archive.get_bytes("test/world.bin"), bytes((1, 2, 3, 4, 5)))
        self.assertEqual(archive.entries["test/hello.txt"].offset, 56 + 142)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)

    def test_independent_binary_fixture_has_images_but_no_verified_delays(self):
        archive = PvfArchive(PROJECT / "research/pvf_fixture.pvf")
        animation = load_animation(archive, "test/move.ani")
        self.assertEqual(len(animation.frames), 2)
        self.assertEqual([(f.image_path, f.x, f.y) for f in animation.frames],
                         [("test/resource.img", 10, 20), ("test/resource.img", 30, 40)])
        self.assertFalse(animation.timing_verified)
        self.assertIsNone(animation.total_duration_ms)
        self.assertTrue(all(f.duration_ms is None for f in animation.frames))

    def test_independent_text_fixture_retains_per_pose_delay_and_origin(self):
        data = (PROJECT / "research/pvf_fixture.ani").read_bytes()
        animation = parse_animation(data, "test.ani")
        self.assertEqual([f.duration_ms for f in animation.frames], [80, 80, 80, 80, 200])
        self.assertEqual(animation.total_duration_ms, 520)
        self.assertTrue(animation.timing_verified)
        self.assertEqual([(f.x, f.y) for f in animation.frames], [(-100, -200)] * 5)


class AniSafetyTests(unittest.TestCase):
    @staticmethod
    def binary(delays=(17, 93, 0), extra_property=None):
        resource = b"character/test.img\0"
        result = struct.pack("<HHi", len(delays), 1, len(resource)) + resource + struct.pack("<HHb", 1, 0, 1)
        for index, delay in enumerate(delays):
            properties = struct.pack("<Hi", 12, delay)
            if extra_property is not None:
                properties += struct.pack("<H", extra_property)
            result += struct.pack("<HhHiiH", 0, 0, index, -3, 4, 1 + (extra_property is not None)) + properties
        return result

    def test_binary_millisecond_values_are_not_replaced_by_fps(self):
        animation = parse_binary_animation(self.binary())
        self.assertEqual([f.duration_ms for f in animation.frames], [17, 93, 0])
        self.assertEqual([f.image_index for f in animation.frames], [0, 1, 2])
        self.assertEqual(animation.total_duration_ms, 110)
        self.assertTrue(animation.loop)

    def test_unknown_property_stops_instead_of_losing_frame_alignment(self):
        with self.assertRaisesRegex(AnimationFormatError, "property 65530"):
            parse_binary_animation(self.binary((50,), extra_property=65530))

    def test_truncation_stops_instead_of_emitting_partial_animation(self):
        with self.assertRaises(AnimationFormatError):
            parse_binary_animation(self.binary()[:-1])

    def test_missing_and_negative_delays_remain_unresolved(self):
        missing = parse_animation("#PVF_File\n[FRAME MAX] 1\n[FRAME000]\n[IMAGE] `a.img` 0\n")
        self.assertIsNone(missing.frames[0].duration_ms)
        self.assertFalse(missing.timing_verified)
        negative = parse_binary_animation(self.binary((-1,)))
        self.assertEqual(negative.frames[0].duration_ms, -1)
        self.assertFalse(negative.timing_verified)

    def test_foreign_official_header_is_diagnostic(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Script.pvf"
            path.write_bytes(bytes.fromhex("e87b092f67034da795f6a12dbc8a410a") + bytes(144))
            with self.assertRaisesRegex(PvfFormatError, "official-client variant"):
                PvfArchive(path)


class SourceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        sources = {
            "character/character.lst": "#PVF_File\n0 `unit/unit.chr`\n",
            "character/unit/unit.chr": "#PVF_File\n[job] `[unit]`\n[name] `Unit source`\n[growtype name] `Base` `First path` `Second path`\n[stand animation] `animation/stand.ani`\n",
            "character/unit/animation/stand.ani": "#PVF_File\n[FRAME MAX] 1\n[FRAME000]\n[IMAGE] `unit.img` 7\n[DELAY] 350\n",
            "character/unit/animation/stand.ani.als": "#PVF_File\n[use animation] `glow.ani` `glow`\n[add] 0 10 `glow`\n",
            "character/unit/animation/glow.ani": "#PVF_File\n[FRAME MAX] 1\n[FRAME000]\n[IMAGE] `glow.img` 2\n[DELAY] 350\n",
            "skill/unitskill.lst": "#PVF_File\n10 `unit/direct.skl`\n11 `unit/dynamic.skl`\n12 `unit/passive.skl`\n",
            "skill/unit/direct.skl": "#PVF_File\n[name] `Direct source`\n[type] `[active]`\n[skill fitness growtype] 1\n[/skill fitness growtype]\n[animation] `character/unit/animation/stand.ani`\n",
            "skill/unit/dynamic.skl": "#PVF_File\n[name] `Runtime source`\n[script] `sqr/unit/runtime.nut`\n",
            "skill/unit/passive.skl": "#PVF_File\n[name] `Passive source`\n[type] `[passive]`\n[growtype maximum level] 1 0 1\n",
            "sqr/unit/runtime.nut": 'function state() { return "character/unit/animation/stand.ani"; }',
        }
        for name, text in sources.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.catalog = Catalog(self.root)

    def tearDown(self):
        self.folder.cleanup()

    def test_catalog_uses_source_registries_names_and_growth_names(self):
        characters = self.catalog.characters()
        self.assertEqual([(c.registry_id, c.key, c.name) for c in characters], [(0, "unit", "Unit source")])
        self.assertEqual([j.name for j in self.catalog.jobs("unit")], ["Base", "First path", "Second path"])
        actions = self.catalog.actions("unit")
        self.assertEqual([(a.name, a.animation_path) for a in actions], [("stand animation", "character/unit/animation/stand.ani")])

    def test_dynamic_scripts_are_not_falsely_promoted_to_skill_sequences(self):
        skills = self.catalog.skills("unit")
        self.assertEqual([s.registry_id for s in skills], [10, 11, 12])
        self.assertEqual([s.status for s in skills], ["explicit-references", "dynamic-script", "passive"])
        self.assertEqual(skills[0].job_indices, (1,))
        self.assertEqual(skills[1].animation_paths, ())
        self.assertEqual(skills[1].script_paths, ("sqr/unit/runtime.nut",))
        self.assertEqual([s.registry_id for s in self.catalog.skills("unit", 1)], [10, 11])
        self.assertEqual([s.registry_id for s in self.catalog.skills("unit", 2)], [11, 12])

    def test_als_attachments_keep_explicit_source_layer_and_frame(self):
        animation = self.catalog.animation("character/unit/animation/stand.ani")
        self.assertEqual(animation.total_duration_ms, 350)
        self.assertEqual(len(animation.attachments), 1)
        attachment = animation.attachments[0]
        self.assertEqual((attachment.animation_path, attachment.start_frame, attachment.layer),
                         ("character/unit/animation/glow.ani", 0, 10))

    def test_paths_cannot_escape_extracted_folder(self):
        source = DirectorySource(self.root)
        self.assertNotIn("../outside.ani", source)
        with self.assertRaises(ValueError):
            normalize_path("../outside.ani")


if __name__ == "__main__":
    unittest.main()
