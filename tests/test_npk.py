"""Format-level regression tests use synthetic assets, never bundled game data."""
from __future__ import annotations

from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT), str(PROJECT / "vendor")]
from dfo_reader.image_decode import ImgImage, ImgError, UnsupportedImgError
from dfo_reader.npk import NpkArchive, NpkError, NPK_MAGIC, NPK_NAME_KEY


def row(fmt=16, compression=6, w=1, h=1, payload=b"", x=2, y=3, canvas=(10, 12), size=None):
    if size is None:
        size = len(payload)
    return struct.pack("<9i", fmt, compression, w, h, size, x, y, *canvas)


def img2(rows, payloads, version=2, extra=b"", padding=b""):
    table = b"".join(rows)
    return (b"Neople Img File\x00" + struct.pack("<4i", len(table) + len(padding), 0, version, len(rows))
            + extra + table + padding + b"".join(payloads))


def palette(colors):
    return struct.pack("<i", len(colors)) + bytes(v for color in colors for v in color)


def archive_bytes(images):
    offset = 20 + len(images) * 264
    records, payloads = [], []
    for name, data in images:
        raw = name.encode("utf-8").ljust(256, b"\0")
        encoded = bytes(a ^ b for a, b in zip(raw, NPK_NAME_KEY))
        records.append(struct.pack("<II", offset, len(data)) + encoded)
        payloads.append(data)
        offset += len(data)
    return NPK_MAGIC + struct.pack("<I", len(images)) + b"".join(records + payloads)


def dds4(block, fourcc=b"DXT1"):
    # A standard 4 × 4 DirectDraw surface with one block and no mipmaps.
    header = bytearray(128)
    header[:4] = b"DDS "
    struct.pack_into("<7I", header, 4, 124, 0x81007, 4, 4, len(block), 0, 0)
    struct.pack_into("<II4s", header, 76, 32, 4, fourcc)
    struct.pack_into("<I", header, 108, 0x1000)
    return bytes(header) + block


class ArchiveTests(unittest.TestCase):
    def test_index_lookup_ranges_and_read_only_source(self):
        payload = zlib.compress(bytes((30, 20, 10, 255)))
        image = img2([row(payload=payload)], [payload])
        source = archive_bytes([("sprite/test/a.img", image), ("sprite/test/b.img", image)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.NPK"
            path.write_bytes(source)
            with NpkArchive(path) as archive:
                self.assertEqual(len(archive.entries), 2)
                self.assertEqual(archive.entry("SPRITE/TEST/A.IMG").index, 0)
                self.assertEqual(archive.entries_by_name["sprite/test/b.img"].index, 1)
                self.assertEqual(archive.image(0).get_frame(0).image.getpixel((0, 0)), (10, 20, 30, 255))
                with self.assertRaises(NpkError):
                    archive.read_range(0, len(image) - 1, 2)
                with self.assertRaises(IndexError):
                    archive.entry(-1)
            self.assertEqual(path.read_bytes(), source)

    def test_malformed_archive_bounds_and_magic(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.npk"
            path.write_bytes(b"Not an NPK")
            with self.assertRaises(NpkError):
                NpkArchive(path)
            data = bytearray(archive_bytes([("sprite/test.img", b"x")]))
            struct.pack_into("<I", data, 20, 0x7FFFFFFF)
            path.write_bytes(data)
            with self.assertRaises(NpkError):
                NpkArchive(path)


class FrameTests(unittest.TestCase):
    def test_v2_bgra_padding_and_forward_links(self):
        pixels = bytes((7, 30, 240, 128))
        compressed = zlib.compress(pixels)
        image = ImgImage(img2([struct.pack("<ii", 17, 1), row(payload=compressed, x=-2)],
                              [compressed], padding=b"\x00" * 8))
        self.assertEqual(image.frame_count, 2)
        first = image.get_frame(0)
        self.assertEqual(first.linked_to, 1)
        self.assertEqual(first.source_index, 1)
        self.assertEqual(first.x, -2)
        self.assertEqual(first.image.getpixel((0, 0)), (240, 30, 7, 128))
        self.assertEqual(first.to_canvas().getbbox(), None)  # negative x clips crop
        image.get_frame(0).image.putpixel((0, 0), (0, 0, 0, 0))
        self.assertEqual(image.get_frame(1).image.getpixel((0, 0)), (240, 30, 7, 128))

    def test_v1_interleaved_and_v2_raw_16bit_size_quirk(self):
        pixels = struct.pack("<H", 0xFC00)  # opaque red in ARGB1555
        metadata = row(fmt=14, compression=5, payload=pixels, size=4)
        v1 = b"Neople Image File\x00" + struct.pack("<H3i", 0, 0, 1, 1) + metadata + pixels
        for data in (v1, img2([metadata], [pixels])):
            image = ImgImage(data)
            self.assertEqual(image.get_frame(0).image.getpixel((0, 0)), (255, 0, 0, 255))
        rgba4444 = struct.pack("<H", 0x8F70)
        image = ImgImage(img2([row(fmt=15, compression=5, payload=rgba4444, size=4)], [rgba4444]))
        self.assertEqual(image.get_frame(0).image.getpixel((0, 0)), (255, 119, 0, 136))

    def test_v4_palette_preserves_partial_alpha(self):
        colors = [(255, 0, 0, 0), (5, 90, 200, 127)]
        payload = zlib.compress(b"\x01\x00")
        image = ImgImage(img2([row(w=2, payload=payload)], [payload], 4, palette(colors)))
        self.assertEqual(image.get_frame(0).image.getpixel((0, 0)), colors[1])
        self.assertEqual(image.get_frame(0).image.getpixel((1, 0)), colors[0])

    def test_v6_multiple_palettes(self):
        payload = zlib.compress(b"\x00")
        extras = struct.pack("<i", 2) + palette([(10, 20, 30, 40)]) + palette([(90, 80, 70, 60)])
        image = ImgImage(img2([row(payload=payload)], [payload], 6, extras))
        self.assertEqual(image.palette_count, 2)
        self.assertEqual(image.get_frame(0, 0).image.getpixel((0, 0)), (10, 20, 30, 40))
        self.assertEqual(image.get_frame(0, 1).image.getpixel((0, 0)), (90, 80, 70, 60))
        with self.assertRaises(IndexError):
            image.get_frame(0, 2)

    def test_relocated_zlib_header_and_empty_frame(self):
        zipped = zlib.compress(bytes((7, 30, 240, 128)))
        relocated = zipped[2:] + zipped[:2]
        image = ImgImage(img2([row(payload=relocated)], [relocated]))
        self.assertEqual(image.get_frame(0).image.getpixel((0, 0)), (240, 30, 7, 128))
        empty = ImgImage(img2([row(w=0, h=0, size=0)], []))
        self.assertEqual(empty.get_frame(0).image.size, (0, 0))

    def test_dxt1_dxt3_dxt5(self):
        rgb = struct.pack("<HHI", 0xF800, 0x07E0, 0)
        for fmt, block in [(18, rgb), (19, b"\xff" * 8 + rgb), (20, b"\xff\x00" + b"\0" * 6 + rgb)]:
            zipped = zlib.compress(block)
            image = ImgImage(img2([row(fmt=fmt, w=4, h=4, payload=zipped)], [zipped]))
            self.assertEqual(image.get_frame(0).image.getpixel((3, 3)), (255, 0, 0, 255))

    def test_v5_dds_atlas_crop_and_rotation(self):
        # Rows alternate red/green, so rotation is observable in a 2 × 3 crop.
        indices = sum((0 if y % 2 == 0 else 1) << (2 * (y * 4 + x)) for y in range(4) for x in range(4))
        texture = dds4(struct.pack("<HHI", 0xF800, 0x07E0, indices))
        zipped = zlib.compress(texture)
        extra = struct.pack("<2i", 1, 0) + palette([]) + struct.pack("<7i", 0, 18, 0, len(zipped), len(texture), 4, 4)
        metadata = row(fmt=18, compression=7, w=3, h=2, size=0) + struct.pack("<7i", 0, 0, 0, 0, 2, 3, 1)
        image = ImgImage(img2([metadata], [zipped], 5, extra))
        result = image.get_frame(0).image
        self.assertEqual(result.size, (3, 2))
        self.assertEqual(result.getpixel((0, 0)), (255, 0, 0, 255))
        self.assertEqual(result.getpixel((1, 0)), (0, 255, 0, 255))

    def test_links_cycles_invalid_palette_and_bounded_inflate(self):
        image = ImgImage(img2([struct.pack("<ii", 17, 1), struct.pack("<ii", 17, 0)], []))
        with self.assertRaisesRegex(ImgError, "Cyclic"):
            image.get_frame(0)
        with self.assertRaises(ImgError):
            ImgImage(img2([struct.pack("<ii", 17, 5)], []))
        payload = zlib.compress(b"\xff")
        image = ImgImage(img2([row(payload=payload)], [payload], 4, palette([(0, 0, 0, 0)])))
        with self.assertRaisesRegex(ImgError, "Palette index"):
            image.get_frame(0)
        bomb = zlib.compress(b"a" * 1_000_000)
        image = ImgImage(img2([row(payload=bomb)], [bomb]))
        with self.assertRaises(ImgError):
            image.get_frame(0)

    def test_truncated_unknown_and_excessive_dimensions(self):
        with self.assertRaises(ImgError):
            ImgImage(b"Neople Img")
        with self.assertRaises(UnsupportedImgError):
            ImgImage(img2([], [], 99))
        with self.assertRaises(ImgError):
            ImgImage(img2([row(w=1_000_000)], []))
        with self.assertRaises(ImgError):
            ImgImage(img2([row(size=90)], []))

    def test_lazy_range_reader_and_bounded_cache(self):
        payload = zlib.compress(bytes((1, 2, 3, 255)))
        data = img2([row(payload=payload)], [payload]) + b"\0" * 1_000_000
        reads = []
        def read(offset, size):
            reads.append((offset, size))
            return data[offset:offset + size]
        image = ImgImage(read, length=len(data), cache_bytes=4)
        self.assertLess(sum(n for _, n in reads), len(data) // 10)
        image.get_frame(0)
        count = len(reads)
        image.get_frame(0)
        self.assertEqual(len(reads), count)
        self.assertLessEqual(image._cache_size, 4)
        image.clear_cache()
        image.get_frame(0)
        self.assertGreater(len(reads), count)


if __name__ == "__main__":
    unittest.main()
