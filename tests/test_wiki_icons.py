from io import BytesIO
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse

from PIL import Image

from dfo_reader.skill_icons import wiki_icon_ref
from dfo_reader.wiki_icons import WikiIconProvider, skill_page_url, BATCH_SIZE, MAX_REQUESTS


class WikiIconTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.cache = Path(self.folder.name)
        stream = BytesIO()
        image = Image.new("RGBA", (28, 28), (17, 93, 41, 0))
        image.putpixel((9, 6), (255, 163, 11, 255))
        image.save(stream, "PNG")
        self.raw = stream.getvalue()
        self.pixels = image.tobytes()
        self.calls = []
        self.now = 1000000
        self.available = True
        self.missing = False
        self.ambiguous = False
        self.bad_hash = False
        self.legacy_only = False
        self.provider = self.make_provider()

    def make_provider(self):
        return WikiIconProvider(self.cache, fetch=self.fetch, clock=lambda: self.now, allow_network=True)

    def fetch(self, url, limit):
        self.calls.append(url)
        self.assertGreater(limit, 0)
        if not self.available or (self.legacy_only and urlparse(url).hostname == "wiki.dfo.world"):
            raise OSError("offline fixture")
        query = parse_qs(urlparse(url).query)
        if query.get("action") == ["ask"]:
            import re
            titles = re.findall(r"\[\[([^\]]+)\]\]", query["query"][0])
            rows = {}
            for title in titles:
                icons = [{"fulltext": "File:Explicit different artwork.png", "namespace": 6, "exists": "1"}]
                if self.missing:
                    icons = []
                if self.ambiguous:
                    icons *= 2
                rows[title] = {"fulltext": title, "fullurl": skill_page_url(title), "namespace": 0, "exists": "1",
                               "printouts": {"Has icon": icons}}
            return json.dumps({"query": {"results": rows, "meta": {"hash": "fixture binding"}}}).encode()
        if query.get("action") == ["query"]:
            pages = {}
            for number, title in enumerate(query["titles"][0].split("|"), 1):
                self.assertLessEqual(len(query["titles"][0].split("|")), 50)
                row = {"title": title, "pageid": number, "ns": 6 if title.startswith("File:") else 0, "lastrevid": 42}
                if row["ns"] == 6:
                    row["imageinfo"] = [{"mime": "image/png", "sha1": "0" * 40 if self.bad_hash else hashlib.sha1(self.raw).hexdigest(),
                                         "width": 28, "height": 28, "size": len(self.raw), "url": "https://wiki.dfo.world/images/e/ef/Explicit_different_artwork.png"}]
                pages[str(number)] = row
            return json.dumps({"query": {"pages": pages}}).encode()
        self.assertTrue(url.endswith("Explicit_different_artwork.png"))
        return self.raw

    def test_exact_page_property_fetches_original_different_named_file(self):
        cell = self.provider.reference_icon("Example Skill")
        self.assertEqual((cell.status, cell.icon_kind, cell.thumbnail.size), ("ok", "wiki_reference_icon", (28, 28)))
        self.assertEqual(cell.thumbnail.tobytes(), self.pixels)
        self.assertEqual(len(self.calls), 3)
        self.assertIn("Explicit_different_artwork.png", cell.source_paths[1])
        self.assertIn("#Description", "\n".join(cell.notes))
        self.assertIn(hashlib.sha256(self.raw).hexdigest(), "\n".join(cell.notes))
        self.assertEqual(next(self.cache.glob("*.png")).read_bytes(), self.raw)

    def test_bulk_metadata_makes_two_requests_then_lazy_images_reuse_blob(self):
        self.provider.prepare_references([(f"Skill {i}", "") for i in range(BATCH_SIZE)])
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(list(self.cache.glob("*.png")))
        for i in range(BATCH_SIZE):
            self.assertEqual(self.provider.reference_icon(f"Skill {i}").status, "ok")
        self.assertEqual(len(self.calls), 3)

    def test_local_cache_reopens_offline_without_network(self):
        self.assertEqual(self.provider.reference_icon("Cached").status, "ok")
        self.available = False
        self.calls.clear()
        cell = self.make_provider().reference_icon("Cached")
        self.assertEqual(cell.status, "ok")
        self.assertEqual(self.calls, [])

    def test_expired_cache_remains_usable_offline_and_backs_off(self):
        self.provider.reference_icon("Old")
        self.now += 8 * 24 * 3600
        self.available = False
        self.calls.clear()
        provider = self.make_provider()
        self.assertEqual(provider.reference_icon("Old").status, "ok")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(provider.reference_icon("Old").status, "ok")
        self.assertEqual(len(self.calls), 2)

    def test_missing_and_ambiguous_bindings_do_not_guess_title_png(self):
        for attribute in ("missing", "ambiguous"):
            setattr(self, attribute, True)
            cell = self.provider.reference_icon(attribute)
            self.assertEqual(cell.status, "unavailable")
            setattr(self, attribute, False)
        self.assertFalse(any("/images/" in url for url in self.calls))

    def test_corrupt_cached_image_is_replaced_by_bound_original(self):
        self.provider.reference_icon("Corrupt")
        blob = next(self.cache.glob("*.png"))
        blob.write_bytes(b"changed")
        self.calls.clear()
        self.assertEqual(self.make_provider().reference_icon("Corrupt").thumbnail.tobytes(), self.pixels)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(blob.read_bytes(), self.raw)

    def test_sha1_mismatch_does_not_display_download(self):
        self.bad_hash = True
        cell = self.provider.reference_icon("Mismatch")
        self.assertEqual(cell.status, "unavailable")
        self.assertIsNone(cell.thumbnail)
        self.assertFalse(list(self.cache.glob("*.png")))

    def test_encoded_oversized_canvas_is_rejected_before_image_decode(self):
        self.raw = self.raw[:16] + (50000).to_bytes(4, "big") * 2 + self.raw[24:]
        cell = self.provider.reference_icon("Oversized header")
        self.assertEqual(cell.status, "unavailable")
        self.assertIsNone(cell.thumbnail)
        self.assertFalse(list(self.cache.glob("*.png")))

    def test_untrusted_or_mismatched_page_identity_never_requests(self):
        for url in ("https://example.test/view/Skill", "https://wiki.dfo.world/view/Other"):
            cell = self.provider.reference_icon("Skill", page_url=url)
            self.assertEqual(cell.status, "unavailable")
        self.assertIsNone(wiki_icon_ref("Skill", "https://example.test/view/Skill"))
        self.assertEqual(self.calls, [])

    def test_legacy_source_and_api_host_supported_without_native_claim(self):
        self.legacy_only = True
        ref = wiki_icon_ref("Skill", "https://wiki.dfo-world.com/view/Skill")
        self.assertEqual((ref.source_kind, ref.image_index), ("wiki_reference_icon", -1))
        # Legacy API fallback; fixture's explicit image remains on canonical host.
        self.legacy_only = False
        cell = self.provider.reference_icon("Skill", page_url="http://wiki.dfo-world.com/view/Skill")
        self.assertEqual(cell.status, "ok")
        self.legacy_only = True
        self.assertEqual(self.provider.prepare_references((("Legacy", ""),)), ())
        self.assertTrue(any(urlparse(url).hostname == "wiki.dfo-world.com" for url in self.calls))

    def test_progress_cancellation_propagates_before_request(self):
        def cancel(message):
            raise RuntimeError("cancelled")
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.provider.reference_icon("Cancel", progress=cancel)
        self.assertEqual(self.calls, [])

    def test_invalid_metadata_or_cache_shape_does_not_break_panel(self):
        bad = WikiIconProvider(self.cache, fetch=lambda url, limit: b'{"query":{"results":[]}}', allow_network=True)
        self.assertEqual(bad.reference_icon("Broken").status, "unavailable")
        self.provider._path("Corrupt JSON shape").write_text('[]', encoding="utf-8")
        self.assertEqual(self.provider.reference_icon("Corrupt JSON shape").status, "ok")

    def test_request_count_is_bounded_and_network_failure_is_negative_cached(self):
        diagnostics = self.provider.prepare_references(( (f"Bound {i}", "") for i in range(MAX_REQUESTS + 50)))
        self.assertTrue(diagnostics)
        self.assertEqual(len(self.provider._records), MAX_REQUESTS)
        self.available = False
        self.calls.clear()
        self.assertEqual(self.provider.reference_icon("Offline").status, "unavailable")
        self.assertEqual(self.provider.reference_icon("Offline").status, "unavailable")
        self.assertEqual(len(self.calls), 2)


if __name__ == "__main__":
    unittest.main()
