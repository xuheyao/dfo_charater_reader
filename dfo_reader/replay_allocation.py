"""Bounded allocation preflight for a selected supported SkillReplay source.

This streams and discards the two compressed blocks. It only counts declared
frame/coordinate sizes for allocation admission; the unchanged replay parser
still validates CRC, command meaning, samples and timing. No payload is saved.
"""
from pathlib import Path
import struct
import zlib

from .skill_replay import ReplayFormatError


class _FrameCounts:
    def __init__(self):
        self.stage, self.partial, self.skip = "tick", bytearray(), 0
        self.frames, self.draws = 0, 0

    def feed(self, data):
        view = memoryview(data)
        position = 0
        while position < len(view):
            if self.skip:
                amount = min(self.skip, len(view) - position)
                position += amount
                self.skip -= amount
                if not self.skip:
                    self.stage = "positions" if self.stage == "commands" else "tick"
                continue
            amount = min(4 - len(self.partial), len(view) - position)
            self.partial.extend(view[position:position + amount])
            position += amount
            if len(self.partial) < 4:
                continue
            value = struct.unpack("<I", self.partial)[0]
            self.partial.clear()
            if self.stage == "tick":
                self.stage = "command_size"
            elif self.stage == "command_size":
                if value % 4 or value > 4 * 50_000:
                    raise ReplayFormatError("Replay command-index size exceeds the allocation preflight bound.")
                self.skip, self.stage = value, "commands" if value else "positions"
            elif self.stage == "positions":
                if value % 4 or value > 4 * 50_000:
                    raise ReplayFormatError("Replay coordinate size exceeds the allocation preflight bound.")
                self.frames += 1
                self.draws += value // 4
                if self.frames > 25_000 or self.draws > 1_000_000:
                    raise ReplayFormatError("Replay samples exceed the allocation preflight bound.")
                self.skip, self.stage = value, "coordinates" if value else "tick"

    def complete(self):
        if self.stage != "tick" or self.skip or self.partial:
            raise ReplayFormatError("Replay frame block is truncated in allocation preflight.")


def replay_allocation_estimate(path, progress=None):
    path = Path(path)
    before = path.stat()
    if not 22 <= before.st_size <= 64 * 1024 * 1024:
        raise ReplayFormatError("Replay input size is outside the supported bound.")
    counts, decoded = _FrameCounts(), 0
    with path.open("rb") as stream:
        header = stream.read(18)
        if len(header) != 18 or header[8] != 1 or header[13] != 0:
            raise ReplayFormatError("Unsupported SkillReplay outer header.")
        start = 18 + struct.unpack_from("<I", header, 14)[0]
        if not 18 <= start < before.st_size - 8:
            raise ReplayFormatError("Replay metadata length is invalid.")
        stream.seek(start)
        for block in range(2):
            size = stream.read(4)
            if len(size) != 4:
                raise ReplayFormatError("Replay compressed block is missing.")
            remaining = struct.unpack("<I", size)[0]
            if remaining > before.st_size - stream.tell():
                raise ReplayFormatError("Replay compressed block exceeds source bounds.")
            decoder = zlib.decompressobj()
            while remaining:
                data = stream.read(min(64 * 1024, remaining))
                if not data:
                    raise ReplayFormatError("Replay compressed block is truncated.")
                remaining -= len(data)
                try:
                    while data:
                        value = decoder.decompress(data, 64 * 1024)
                        data = decoder.unconsumed_tail
                        decoded += len(value)
                        if decoded > 128 * 1024 * 1024:
                            raise ReplayFormatError("Replay blocks exceed the decoded-size limit.")
                        if block == 0:
                            counts.feed(value)
                        if progress:
                            progress("核對錄製載入大小與取樣數…")
                except zlib.error as exc:
                    raise ReplayFormatError("Invalid SkillReplay zlib block.") from exc
            if not decoder.eof or decoder.unused_data:
                raise ReplayFormatError("Replay block is truncated or has unparsed compressed bytes.")
        if stream.tell() != before.st_size:
            raise ReplayFormatError("Unsupported extra replay blocks.")
    counts.complete()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ReplayFormatError("Replay source changed during allocation preflight.")
    # Conservative accounting for buffers, Python strings/objects and sample
    # structures. Actual process measurements remain part of shared admission.
    peak = 4 * 1024 * 1024 + before.st_size * 2 + decoded * 12 + counts.draws * 4096 + counts.frames * 2048
    return {"input_bytes": before.st_size, "decoded_bytes": decoded,
            "frames": counts.frames, "draws": counts.draws, "estimated_peak_bytes": peak}
