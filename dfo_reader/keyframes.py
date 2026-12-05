"""Read-only time navigation over source samples; never rewrites animation data."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
import re
from typing import Any, Iterable, Sequence


def _value(item: Any, name: str, default: Any = None) -> Any:
    return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)


@dataclass(frozen=True)
class TimeSegment:
    first_sample: int
    last_sample: int
    start_ms: int
    duration_ms: int
    kind: str
    body_identity: tuple[tuple[str, Any], ...] | None = None

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms

    @property
    def sample_count(self) -> int:
        return self.last_sample - self.first_sample + 1


def _body_state(frame: Any) -> tuple[str, tuple[tuple[str, Any], ...] | None, bool]:
    body = [layer for layer in _value(frame, "layers", ()) if _value(layer, "kind", "body") == "body"]
    if not body:
        return "no_body", (), True
    identities = set()
    for layer in body:
        source = str(_value(layer, "source", "")).split(";REP=", 1)[0].strip()
        stable = source.replace("\\", "/").casefold()
        if re.search(r"::.+#img\d+$", stable):
            identities.add(("source", stable))
        elif _value(layer, "image") is not None:
            identities.add(("image", id(_value(layer, "image"))))
        else:
            return "unverified_body", None, False
    # A shadow draw can repeat the same image with different color/position.
    # Identity is a set; rendering attributes and tick values are not pose keys.
    return "pose", tuple(sorted(identities)), True


def build_segments(frames: Iterable[Any], durations_ms: Sequence[int], *, recorded: bool = False,
                   image_sheet: bool = False) -> tuple[TimeSegment, ...]:
    samples = tuple(frames)
    if len(samples) != len(durations_ms):
        raise ValueError("Each source sample needs its own navigation duration")
    result: list[TimeSegment] = []
    elapsed = 0
    for index, (frame, raw_duration) in enumerate(zip(samples, durations_ms)):
        duration = int(raw_duration)
        if duration < 0:
            raise ValueError("Navigation durations cannot be negative")
        local_index = _value(frame, "local_segment_index")
        local_span = type(local_index) is int and local_index >= 0
        if local_span:
            kind, identity, reliable = "local_segment", (("local_segment_index", local_index),), True
        elif recorded:
            kind, identity, reliable = _body_state(frame)
        else:
            kind, identity, reliable = ("image" if image_sheet else "source_frame"), None, False
        # Every zero-duration source sample remains an independently selectable
        # marker, including a terminal sample that repeats the previous pose.
        if ((local_span or recorded and reliable and duration > 0) and result and (local_span or result[-1].duration_ms > 0)
                and result[-1].kind == kind and result[-1].body_identity == identity):
            result[-1] = replace(result[-1], last_sample=index,
                                 duration_ms=result[-1].duration_ms + duration)
        else:
            result.append(TimeSegment(index, index, elapsed, duration, kind, identity))
        elapsed += duration
    return tuple(result)


def segment_for_sample(segments: Sequence[TimeSegment], sample_index: int) -> int:
    if not segments:
        return -1
    return max(0, min(len(segments) - 1,
                      bisect_right([segment.first_sample for segment in segments], sample_index) - 1))
