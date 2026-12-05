from pathlib import Path
import json
import hashlib
import sqlite3
import tempfile
import unittest

from dfo_reader.public_catalog import PublicCatalog, ResourceCandidate


class PublicCatalogTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.rows = []
        for pageid, base, owner, removed in ((1, "Male Slayer", "Male source job", False),
                                             (2, "Female Slayer", "Female source job", False),
                                             (3, "Male Slayer", "Male source job", True)):
            self.rows.append({"pageid": pageid, "title": "Skill " + str(pageid), "type": "Active",
                "removed": removed, "url": "https://example.test/skill/" + str(pageid), "revid": 123,
                "revision_timestamp": "2026-01-02T03:04:05Z", "owners": [{"base": base,
                    "base_cn": "Male source" if base.startswith("Male") else "Female source", "name": owner,
                    "name_cn": owner, "family": "swordman"}]})
        (self.root / "公开技能目录.json").write_text(json.dumps(self.rows), encoding="utf-8")

    def tearDown(self):
        self.folder.cleanup()

    def test_names_ownership_and_revisions_remain_source_derived(self):
        catalog = PublicCatalog(self.root)
        self.assertEqual(len(catalog.characters()), 2)
        male = next(c for c in catalog.characters() if c.key == "Male Slayer")
        female = next(c for c in catalog.characters() if c.key == "Female Slayer")
        self.assertEqual([s.pageid for s in catalog.skills(male)], [1])
        self.assertEqual([s.pageid for s in catalog.skills(female)], [2])
        self.assertEqual([s.pageid for s in catalog.skills(male, include_removed=True)], [1, 3])
        skill = catalog.skills(male)[0]
        self.assertEqual(skill.animation_paths, ())
        self.assertEqual(skill.status, "animation-unresolved")
        self.assertIn("https://example.test/skill/1", catalog.detail(skill))
        self.assertIn("123", catalog.detail(skill))
        with self.assertRaises(ValueError):
            catalog.skills(male, catalog.jobs(female)[0])

    def test_missing_and_invalid_sources_do_not_fabricate_catalog(self):
        (self.root / "公开技能目录.json").unlink()
        with self.assertRaises(FileNotFoundError):
            PublicCatalog(self.root)
        (self.root / "公开技能目录.json").write_text('[{"title":"missing ownership"}]', encoding="utf-8")
        with self.assertRaises(ValueError):
            PublicCatalog(self.root)
        broken = {**self.rows[0], "owners": ["invalid owner object"]}
        (self.root / "公开技能目录.json").write_text(json.dumps([broken]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "歸屬"):
            PublicCatalog(self.root)
        broken = {**self.rows[0], "pageid": "not an ID"}
        (self.root / "公开技能目录.json").write_text(json.dumps([broken]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ID"):
            PublicCatalog(self.root)

    def test_existing_database_is_read_only_and_candidates_stay_unverified(self):
        database = self.root / "DFO资源关系.sqlite"
        connection = sqlite3.connect(database)
        connection.executescript("CREATE TABLE packages(id INTEGER,filename TEXT);"
            "CREATE TABLE relations(skill_id INTEGER,package_id INTEGER,evidence TEXT,relation_type TEXT,detail TEXT);"
            "INSERT INTO packages VALUES(1,'candidate.npk');"
            "INSERT INTO relations VALUES(1,1,'name candidate','lexical_candidate','not a runtime reference');")
        connection.commit()
        connection.close()
        before = database.stat().st_mtime_ns
        catalog = PublicCatalog(self.root)
        candidates = catalog.resource_candidates(1)
        self.assertEqual(candidates[0].npk, "candidate.npk")
        self.assertFalse(candidates[0].verified_runtime)
        self.assertEqual(candidates[0].relation_type, "lexical_candidate")
        connection = catalog._connect()
        self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 1)
        with self.assertRaises(sqlite3.OperationalError):
            connection.execute("DELETE FROM packages")
        connection.close()
        self.assertEqual(database.stat().st_mtime_ns, before)
        self.assertFalse(Path(str(database) + "-journal").exists())

    def test_replay_names_are_linked_only_within_the_same_owner_folder(self):
        self.rows[0]["title"] = "Auto Guard"
        self.rows[1]["title"] = "Auto Guard"
        (self.root / "公开技能目录.json").write_text(json.dumps(self.rows), encoding="utf-8")
        for folder in ("Swordman", "AtSwordman"):
            path = self.root / "Replay/SkillReplay" / folder
            path.mkdir(parents=True)
            (path / "AutoGuard.rep").write_bytes(b"metadata lookup does not parse replay")
        catalog = PublicCatalog(self.root)
        for owner, expected in (("Male Slayer", "Swordman/AutoGuard.rep"), ("Female Slayer", "AtSwordman/AutoGuard.rep")):
            references = catalog.replay_candidates(catalog.skills(owner)[0], owner)
            self.assertEqual([reference.relative_path for reference in references], [expected])
            self.assertEqual(references[0].match_kind, "same-owner-exact-filename")
        mismatch = ResourceCandidate("sprite_character_swordman_effect_atautoguard.NPK", "name", "lexical", "")
        self.assertFalse(catalog.candidate_compatible(mismatch, "Male Slayer")[0])
        self.assertTrue(catalog.candidate_compatible(mismatch, "Female Slayer")[0])

    def test_plural_name_fallback_is_explicitly_a_candidate_and_keeps_vp_variants(self):
        self.rows[0]["title"] = "Double Barrels"
        (self.root / "公开技能目录.json").write_text(json.dumps(self.rows), encoding="utf-8")
        folder = self.root / "Replay/SkillReplay/Swordman"
        folder.mkdir(parents=True)
        for name in ("DoubleBarrel.rep", "DoubleBarrel_VP1.rep", "DoubleBarrelsUpgrade.rep"):
            (folder / name).write_bytes(b"source")
        catalog = PublicCatalog(self.root)
        references = catalog.replay_candidates(catalog.skills("Male Slayer")[0], "Male Slayer")
        self.assertEqual(len(references), 2)
        self.assertTrue(all(reference.match_kind == "same-owner-singular-name-candidate" for reference in references))

    def test_reviewed_exception_requires_exact_owner_page_and_original_digest(self):
        from unittest.mock import patch
        self.rows[0]["title"] = "Reviewed skill"
        self.rows[1]["title"] = "Reviewed skill"
        (self.root / "公开技能目录.json").write_text(json.dumps(self.rows), encoding="utf-8")
        for folder in ("Swordman", "AtSwordman"):
            path = self.root / "Replay/SkillReplay" / folder
            path.mkdir(parents=True)
            (path / "DifferentInternalName.rep").write_bytes(b"independent fixture")
        links = {("Male Slayer", 1): {"filename": "DifferentInternalName.rep",
            "sha256": hashlib.sha256(b"independent fixture").hexdigest(), "evidence": "reviewed explicit FX reference"}}
        catalog = PublicCatalog(self.root)
        with patch("dfo_reader.skill_links.REVIEWED_REPLAY_LINKS", links):
            male = catalog.replay_candidates(catalog.skills("Male Slayer")[0], "Male Slayer")
            self.assertEqual(len(male), 1)
            self.assertEqual(male[0].match_kind, "reviewed-explicit-fx-reference")
            self.assertEqual(catalog.replay_candidates(catalog.skills("Female Slayer")[0], "Female Slayer"), ())
            (self.root / "Replay/SkillReplay/Swordman/DifferentInternalName.rep").write_bytes(b"changed source")
            self.assertEqual(catalog.replay_candidates(catalog.skills("Male Slayer")[0], "Male Slayer"), ())

    def test_cached_description_requires_original_revision_and_content_hash(self):
        text = "{{SkillPage\n|Description=Hits [[Target|the target]].<br>Then moves.\n|Notes=None\n}}"
        cache = self.root / "source/batch.json"
        cache.parent.mkdir()
        cache.write_text(json.dumps({"query": {"pages": {"1": {"revisions": [{"revid": 123, "*": text}]}}}}), encoding="utf-8")
        self.rows[0].update(cache="source/batch.json", content_sha256=hashlib.sha256(text.encode()).hexdigest())
        (self.root / "公开技能目录.json").write_text(json.dumps(self.rows), encoding="utf-8")
        catalog = PublicCatalog(self.root)
        skill = catalog.skills("Male Slayer")[0]
        self.assertEqual(catalog.source_description(skill), "Hits the target.\nThen moves.")
        cache.write_text(cache.read_text().replace("123", "124"), encoding="utf-8")
        self.assertEqual(catalog.cached_wikitext(skill), "")

    def test_exact_asset_batch_lookup_primes_positive_and_missing_paths_without_writes(self):
        database = self.root / "DFO资源关系.sqlite"
        connection = sqlite3.connect(database)
        connection.executescript("CREATE TABLE packages(id INTEGER,filename TEXT);CREATE TABLE assets(package_id INTEGER,path TEXT);"
            "CREATE INDEX idx_path ON assets(path);INSERT INTO packages VALUES(1,'exact.npk');"
            "INSERT INTO assets VALUES(1,'sprite/exact.img');")
        connection.commit()
        connection.close()
        before = database.stat().st_mtime_ns
        catalog = PublicCatalog(self.root)
        catalog.prime_image_packages(["sprite/exact.img", "sprite/missing.img"])
        from unittest.mock import patch
        with patch.object(catalog, "_connect", side_effect=AssertionError("cache should avoid another database connection")):
            self.assertEqual(catalog.image_package_candidates("sprite/exact.img"), ("exact.npk",))
            self.assertEqual(catalog.image_package_candidates("sprite/missing.img"), ())
        self.assertEqual(database.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
