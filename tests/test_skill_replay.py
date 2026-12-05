"""Independent minimal records: no copyrighted client replay is required."""
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

from dfo_reader.skill_replay import ReplayFormatError, load_replay, parse_replay


def image_record(string_id=0, index=7, *, opcode=3, extension=b""):
    payload = struct.pack("<4I5f3B", string_id, index, 0x80402010, 2, .25, 1., -1., 12., 18., 0, 0, 0)
    payload += extension
    return struct.pack("<II", opcode, len(payload)) + payload


def shader_record(constants=(.5,), *, parameter_kind=6):
    # Hand-authored activation: the constant count controls exactly that many
    # f32 values; the other bytes are opaque source state, not an executable.
    return (struct.pack("<IBIIBII", 19, 1, 23, len(constants), 0, 0, parameter_kind)
            + struct.pack("<" + "f" * len(constants), *constants)
            + struct.pack("<" + "f" * parameter_kind, *([1.] * parameter_kind)))


def container(sequence, dictionary, *, version=1.4, header_size=64, duration=55, suffix=b""):
    metadata = bytearray(header_size)
    metadata[39] = 7  # Absolute offset 57 in the observed outer format.
    struct.pack_into("<I", metadata, 40, duration)
    payload = b"\1" + struct.pack("<f", version) + b"\0" + struct.pack("<I", header_size) + metadata
    for value in (sequence, dictionary):
        encoded = zlib.compress(value)
        payload += struct.pack("<I", len(encoded)) + encoded
    payload += suffix
    return struct.pack("<2I", zlib.crc32(payload), len(payload)) + payload


def fixture(*, commands=None, frames=None, version=1.4, header_size=64, duration=55,
            strings=None, dictionary_suffix=b"", sequence_suffix=b""):
    # Deliberately serialize dictionary IDs out of order and interleave lengths.
    first = image_record()
    second = image_record(index=8)
    wrapped = struct.pack("<3I", 0, 5, 0xFF00FF00) + image_record(1, 9, opcode=4) + struct.pack("<I", 1)
    commands = commands if commands is not None else [(2, first), (3, struct.pack("<I", 44)), (0, second), (1, wrapped)]
    dictionary = bytearray(struct.pack("<I", len(commands)))
    previous = {}
    for key, value in commands:
        length = len(value)
        base = previous.get(length, bytes(length))
        encoded = bytes(a ^ b for a, b in zip(base, value))
        previous[length] = value
        dictionary += struct.pack("<IH" if version >= 1.5 else "<II", key, length) + encoded
    strings = strings if strings is not None else (
        b"sprite/character/unit/equipment/avatar/skin/body.img", b"sprite/character/unit/effect/spark.img")
    dictionary += struct.pack("<I", len(strings))
    for value in strings:
        if version >= 1.5:
            dictionary += bytes((value is not None,))
            if value is None:
                continue
        dictionary += struct.pack("<H" if version >= 1.5 else "<I", len(value)) + value + b"\0"
    dictionary += dictionary_suffix
    sequence = bytearray()
    frames = frames if frames is not None else [(20, (3, 2, 1), ((-40, 200), (12, -8))), (35, (0,), ((14, 20),))]
    for tick, ids, positions in frames:
        sequence += struct.pack("<2I", tick, 4 * len(ids)) + b"".join(struct.pack("<I", key) for key in ids)
        sequence += struct.pack("<I", 4 * len(positions)) + b"".join(struct.pack("<hh", *point) for point in positions)
    sequence += sequence_suffix
    return container(sequence, dictionary, version=version, header_size=header_size, duration=duration)


class ReplayTests(unittest.TestCase):
    def test_source_order_signed_positions_and_same_length_xor_are_preserved(self):
        replay = parse_replay(fixture(), "unit.rep")
        self.assertEqual([frame.tick for frame in replay.frames], [20, 35])
        self.assertEqual([frame.duration_ticks for frame in replay.frames], [15, 20])
        self.assertEqual([layer.image_index for layer in replay.frames[0].layers], [7, 9])
        self.assertEqual(replay.frames[1].layers[0].image_index, 8)
        layer = replay.frames[0].layers[0]
        self.assertEqual((layer.x, layer.y, layer.origin_x, layer.origin_y), (-40, 200, 12., 18.))
        self.assertEqual(layer.rgba, (64, 32, 16, 128))
        self.assertEqual((layer.scale_x, layer.scale_y, layer.blend), (1., -1., 2))
        self.assertEqual(replay.frames[0].layers[1].state_pushes, ((5, 0xFF00FF00),))
        self.assertEqual(replay.frames[0].layers[1].draw_opcode, 4)
        self.assertEqual([layer.role for layer in replay.frames[0].layers], ["body", "effects"])
        self.assertEqual(replay.unknown_commands[0].leading_opcode, 44)
        self.assertEqual(replay.tick_unit, "unverified")
        self.assertIsNone(replay.duration_ms)
        self.assertEqual(replay.frames[0].source_positions, ((-40, 200), (12, -8)))
        self.assertEqual(dict(replay.command_payloads)[2], image_record())

    def test_variable_header_versions_and_zero_last_delta(self):
        for version in (1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6):
            with self.subTest(version=version):
                replay = parse_replay(fixture(version=version, header_size=225, duration=35))
                self.assertAlmostEqual(replay.version, version, places=5)
                self.assertEqual(replay.frames[-1].duration_ticks, 0)
                self.assertEqual(replay.header_duration_ticks, 35)

    def test_viewport_is_an_explicit_recorded_clipping_rectangle(self):
        clip = struct.pack("<I4h", 2, 0, 0, 800, 600)
        replay = parse_replay(fixture(commands=[(0, clip), (1, image_record())],
            frames=[(20, (0, 1), ((1, 2),)), (35, (0, 1), ((3, 4),))]))
        self.assertEqual(replay.viewport, (0, 0, 800, 600))
        self.assertEqual(replay.recorded_clip_rects, (((0, 0, 800, 600), 2),))
        self.assertEqual(replay.frames[0].clip_events, ((0, (0, 0, 800, 600)),))

    def test_shader_wrapper_preserves_raw_shader_without_claiming_its_effect(self):
        shader = shader_record()
        command = struct.pack("<3I", 0, 0, 0) + shader + image_record() + struct.pack("<2I", 1, 20)
        replay = parse_replay(fixture(commands=[(0, command)], frames=[(20, (0,), ((1, 2),))]))
        self.assertEqual(replay.frames[0].layers[0].shader, shader)
        self.assertTrue(any("shader" in warning for warning in replay.warnings))

    def test_sparse_dictionary_ids_and_string_holes_keep_their_source_indices(self):
        for version in (1.5, 1.6):
            with self.subTest(version=version):
                records = [(90_001, image_record(3, 18)), (7, struct.pack("<I", 44)),
                           (60_000, image_record(1, 31)), (800_001, struct.pack("<I", 45))]
                replay = parse_replay(fixture(version=version, commands=records,
                    strings=(None, b"sprite/effect/a.img", b"", b"sprite/effect/b.img", None),
                    frames=[(3, (7, 90_001, 60_000, 90_001), ((-1, 2), (3, -4), (5, 6))),
                            (3, (60_000,), ((8, 9),))], duration=3))
                self.assertEqual(replay.string_presence, (False, True, True, True, False))
                self.assertEqual(replay.strings[2], "")
                self.assertEqual([layer.image_path for layer in replay.frames[0].layers],
                    ["sprite/effect/b.img", "sprite/effect/a.img", "sprite/effect/b.img"])
                self.assertEqual(replay.frames[0].command_ids, (7, 90_001, 60_000, 90_001))
                self.assertEqual([frame.duration_ticks for frame in replay.frames], [0, 0])
                self.assertEqual(replay.command_payloads, tuple(records))
                self.assertEqual(replay.unknown_commands[0].payload, struct.pack("<I", 44))

    def test_extended_image_payload_is_preserved_and_still_consumes_one_position(self):
        extension = b"\x01" + struct.pack("<4h", -3, 4, 70, 71)
        record = image_record(extension=extension)
        replay = parse_replay(fixture(commands=[(0, record)], frames=[(20, (0,), ((8, -9),))]))
        layer = replay.frames[0].layers[0]
        self.assertEqual((layer.image_index, layer.x, layer.y), (7, 8, -9))
        self.assertEqual(layer.source_payload, record[8:])
        self.assertEqual(layer.source_payload[39:], extension)
        self.assertTrue(any("additional rendering parameters" in warning for warning in replay.warnings))
        for extension in (b"x", bytes(8), bytes(10)):
            with self.assertRaisesRegex(ReplayFormatError, "image instruction size"):
                parse_replay(fixture(commands=[(0, image_record(extension=extension))],
                                     frames=[(20, (0,), ((8, -9),))]))

    def test_variable_shader_constants_retain_all_draws_and_paired_coordinates(self):
        for parameter_kind in (4, 6):
            for constant_count in (0, 1, 3, 10, 17):
                with self.subTest(parameter_kind=parameter_kind, constant_count=constant_count):
                    shader = shader_record(tuple(float(i) for i in range(constant_count)), parameter_kind=parameter_kind)
                    command = (struct.pack("<3I", 0, 0, 0) + shader + image_record()
                               + image_record(1, 12) + struct.pack("<2I", 1, 20))
                    replay = parse_replay(fixture(commands=[(0, command)],
                        frames=[(20, (0,), ((1, 2), (-3, 4)))]))
                    self.assertEqual([layer.image_index for layer in replay.frames[0].layers], [7, 12])
                    self.assertEqual([layer.shader for layer in replay.frames[0].layers], [shader, shader])
                    self.assertEqual(dict(replay.command_payloads)[0], command)

    def test_shader_only_external_stack_restore_stays_opaque_without_hiding_an_image_underflow(self):
        state_only = shader_record((1., 2., 3.)) + struct.pack("<I", 1)
        replay = parse_replay(fixture(commands=[(0, state_only), (1, image_record())],
                                     frames=[(20, (0, 1), ((3, 4),))]))
        self.assertEqual(replay.unknown_commands[0].payload, state_only)
        self.assertEqual(replay.unknown_commands[0].references, 1)
        self.assertEqual(len(replay.frames[0].layers), 1)
        with self.assertRaisesRegex(ReplayFormatError, "underflow"):
            parse_replay(fixture(commands=[(0, shader_record() + image_record() + struct.pack("<I", 1))],
                                 frames=[(20, (0,), ((3, 4),))]))

    def test_malformed_sparse_dictionary_and_string_slots_reject_without_fallback(self):
        record = image_record()
        dictionary_cases = [
            struct.pack("<IIH", 1, 5, 3) + b"abc",  # Invalid command length.
            struct.pack("<IIH", 1, 5, 47) + record[:-1],  # Truncated entry.
            struct.pack("<IIH", 1, 5, len(record)) + record + struct.pack("<I", 1) + b"\2",
            struct.pack("<IIH", 1, 5, len(record)) + record + struct.pack("<I", 1) + b"\1\x02\0abX",
        ]
        for dictionary in dictionary_cases:
            with self.assertRaises(ReplayFormatError):
                parse_replay(container(b"", dictionary, version=1.5))
        for version in (1.4, 1.5):
            with self.assertRaisesRegex(ReplayFormatError, "duplicate"):
                parse_replay(fixture(version=version, commands=[(0, record), (0, record)]))
        with self.assertRaisesRegex(ReplayFormatError, "dictionary entry"):
            parse_replay(fixture(version=1.4, commands=[(50_000, record)]))
        with self.assertRaises(ReplayFormatError):
            parse_replay(fixture(version=1.5, commands=[(50_000, record)], strings=(None,),
                                 frames=[(20, (50_000,), ((1, 2),))]))

    def test_shader_truncation_count_limit_and_unknown_trailing_bytes_reject(self):
        invalid_header = bytearray(shader_record())
        struct.pack_into("<I", invalid_header, 9, 4097)
        for shader in (shader_record((1., 2., 3.))[:-1], bytes(invalid_header)):
            with self.assertRaises(ReplayFormatError):
                parse_replay(fixture(commands=[(0, shader + image_record())],
                                     frames=[(20, (0,), ((1, 2),))]))
        with self.assertRaisesRegex(ReplayFormatError, "shader activation header"):
            parse_replay(fixture(commands=[(0, shader_record(parameter_kind=5) + image_record())],
                                 frames=[(20, (0,), ((1, 2),))]))
        for extra in (dict(dictionary_suffix=b"x"), dict(sequence_suffix=b"x")):
            with self.assertRaises(ReplayFormatError):
                parse_replay(fixture(**extra))

    def test_extra_outer_block_and_trailing_compressed_bytes_reject(self):
        value = fixture()
        payload = value[8:] + b"\0\0\0\0"
        value = struct.pack("<II", zlib.crc32(payload), len(payload)) + payload
        with self.assertRaisesRegex(ReplayFormatError, "extra blocks"):
            parse_replay(value)
        value = bytearray(fixture())
        offset = 18 + struct.unpack_from("<I", value, 14)[0]
        length = struct.unpack_from("<I", value, offset)[0]
        value[offset + 4 + length:offset + 4 + length] = b"x"
        struct.pack_into("<I", value, offset, length + 1)
        struct.pack_into("<II", value, 0, zlib.crc32(value[8:]), len(value) - 8)
        with self.assertRaisesRegex(ReplayFormatError, "unparsed compressed bytes"):
            parse_replay(value)

    def test_new_version_is_not_a_bypass_for_undecoded_images_or_clock_resets(self):
        # A hand-authored v1.7-family instruction is not a legacy opcode 3 IMG.
        # Until the complete command/time rules are established, it must never
        # silently consume a coordinate or yield an empty "successful" skill.
        new_family = struct.pack("<I", 43) + bytes(64)
        with self.assertRaisesRegex(ReplayFormatError, "supported image instructions"):
            parse_replay(fixture(version=1.7, commands=[(0, new_family)],
                                 frames=[(20, (0,), ((1, 2),))]))
        with self.assertRaisesRegex(ReplayFormatError, "missing command ID"):
            parse_replay(fixture(version=1.6, commands=[(100, image_record())],
                                 frames=[(20, (100, 101), ((1, 2),))]))
        with self.assertRaisesRegex(ReplayFormatError, "tick order"):
            parse_replay(fixture(version=1.6, frames=[(0, (), ()),
                                 (0xFFFFFE00, (), ()), (0, (), ())]))

    def test_missing_commands_coordinates_or_resources_are_rejected(self):
        for value in (fixture(frames=[(20, (99,), ())]),
                      fixture(frames=[(20, (2,), ())]),
                      fixture(frames=[(20, (2,), ((1, 2), (3, 4)))]),
                      fixture(commands=[(0, image_record(10))], frames=[(20, (0,), ((1, 2),))])):
            with self.assertRaises(ReplayFormatError):
                parse_replay(value)

    def test_unbalanced_or_truncated_render_state_rejects_partial_sequence(self):
        for command in (struct.pack("<3I", 0, 0, 0) + image_record(),
                        image_record() + struct.pack("<I", 1),
                        image_record() + struct.pack("<I", 999)):
            with self.assertRaises(ReplayFormatError):
                parse_replay(fixture(commands=[(0, command)], frames=[(20, (0,), ((1, 2),))]))

    def test_counter_reversal_checksum_and_compression_limit_fail_safely(self):
        with self.assertRaises(ReplayFormatError):
            parse_replay(fixture(frames=[(35, (2,), ((1, 2),)), (20, (2,), ((1, 2),))]))
        corrupt = bytearray(fixture())
        corrupt[-1] ^= 1
        with self.assertRaisesRegex(ReplayFormatError, "CRC32"):
            parse_replay(corrupt)
        with self.assertRaises(ReplayFormatError):
            parse_replay(fixture(), max_decoded_bytes=32)
        with self.assertRaisesRegex(ReplayFormatError, "version"):
            parse_replay(fixture(version=2.0))

    def test_load_is_read_only(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "unit.rep"
            content = fixture()
            path.write_bytes(content)
            before = path.stat().st_mtime_ns
            self.assertEqual(load_replay(path).source_path, str(path))
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(path.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
