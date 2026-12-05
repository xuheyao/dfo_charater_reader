"""Offline references never wait for a website or modify existing cache files."""
from pathlib import Path
import unittest
from unittest.mock import patch

import test_wiki_icons as fixture
from dfo_reader import wiki_icons
from dfo_reader.wiki_icons import WikiIconProvider


class OfflineWikiIconTests(unittest.TestCase):
    setUp = fixture.WikiIconTests.setUp
    make_provider = fixture.WikiIconTests.make_provider
    fetch = fixture.WikiIconTests.fetch

    def snapshot(self):
        return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.cache.iterdir()}

    def forbidden(self, *args, **kwargs):
        self.fail("Offline icon display attempted a website request")

    def test_default_class_and_app_wrappers_do_no_network_for_many_missing_icons(self):
        provider = WikiIconProvider(self.cache, fetch=self.forbidden)
        pairs = tuple((f"Uncached skill {index}", "") for index in range(47))
        self.assertTrue(provider.prepare_references(pairs))
        for name, _ in pairs:
            cell = provider.reference_icon(name)
            self.assertEqual(cell.status, "unavailable")
            self.assertIn("線上圖示查詢已停用", "\n".join(cell.notes))
        with patch.object(wiki_icons, "_fetch", self.forbidden):
            self.assertTrue(wiki_icons.prepare_references(pairs, cache_dir=self.cache))
            self.assertEqual(wiki_icons.reference_icon("App missing", cache_dir=self.cache).status, "unavailable")
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_stale_cached_original_is_read_without_refresh_or_disk_changes(self):
        self.assertEqual(self.provider.reference_icon("Cached original").status, "ok")
        before = self.snapshot()
        self.now += 90 * 24 * 3600
        offline = WikiIconProvider(self.cache, fetch=self.forbidden, clock=lambda: self.now)
        self.assertEqual(offline.prepare_references((("Cached original", ""),)), ())
        cell = offline.reference_icon("Cached original")
        self.assertEqual(cell.thumbnail.tobytes(), self.pixels)
        self.assertEqual(cell.icon_kind, "wiki_reference_icon")
        self.assertIn("由既有快取離線讀取", "\n".join(cell.notes))
        self.assertEqual(self.snapshot(), before)

    def test_missing_or_corrupt_blob_stays_diagnostic_without_repair_or_fetch(self):
        self.provider.reference_icon("Bound original")
        blob = next(self.cache.glob("*.png"))
        for content in (None, b"inconsistent original"):
            if content is None:
                blob.unlink()
            else:
                blob.write_bytes(content)
            before = self.snapshot()
            offline = WikiIconProvider(self.cache, fetch=self.forbidden)
            cell = offline.reference_icon("Bound original")
            self.assertEqual(cell.status, "unavailable")
            self.assertIsNone(cell.thumbnail)
            self.assertIn("未下載替代圖片", "\n".join(cell.notes))
            self.assertEqual(self.snapshot(), before)

    def test_historical_520_is_distinguished_from_current_offline_policy(self):
        def failed_fetch(url, limit):
            raise OSError("HTTP Error 520: upstream unavailable fixture")
        online_fixture = WikiIconProvider(self.cache, fetch=failed_fetch, allow_network=True)
        self.assertEqual(online_fixture.reference_icon("Historical failure").status, "unavailable")
        before = self.snapshot()
        cell = WikiIconProvider(self.cache, fetch=self.forbidden).reference_icon("Historical failure")
        notes = "\n".join(cell.notes)
        self.assertIn("線上圖示查詢已停用", notes)
        self.assertIn("先前線上參考診斷", notes)
        self.assertIn("520", notes)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
