"""Source-only navigation grouping; no decoding, editing, or Qt dependency."""
from __future__ import annotations

import unittest

from dfo_reader.contracts import Frame, Layer, RenderTransform
from dfo_reader.keyframes import build_segments, segment_for_sample


def body(index: int, *, tick: int = 0, x: int = 0, image=None) -> Layer:
    return Layer("body", image, x, 0, "body",
                 rf"C:\source\actor.NPK::sprite/actor.img#IMG{index};REP=Actor.rep;{{tick:{tick}}}",
                 RenderTransform(rgba=(255, 255, 255, max(1, 255 - tick))))


class NavigationSegmentsTests(unittest.TestCase):
    def test_recording_uses_body_identity_not_tick_motion_color_or_shadow_draws(self):
        frames = (Frame(None, 0, (body(6), body(6, x=2)), source_tick=20),
                  Frame(None, 1, (body(6, tick=20, x=50),), source_tick=40),
                  Frame(None, 2, (body(7, tick=40, x=90),), source_tick=60))
        result = build_segments(frames, [10, 20, 30], recorded=True)
        self.assertEqual([(part.first_sample, part.last_sample, part.duration_ms) for part in result],
                         [(0, 1, 30), (2, 2, 30)])
        self.assertEqual(len(result[0].body_identity), 1)
        self.assertEqual([frame.duration_ms for frame in frames], [None, None, None])
        self.assertEqual([frame.source_tick for frame in frames], [20, 40, 60])
        self.assertEqual(frames[1].layers[0].x, 50)

    def test_no_body_interval_is_explicit_and_does_not_carry_a_previous_pose(self):
        frames = (Frame(None, 0, (body(1),)), Frame(None, 1, (body(1),)),
                  Frame(None, 2, (Layer("fx", object(), kind="effects"),)), Frame(None, 3, ()),
                  Frame(None, 4, (body(1),)))
        result = build_segments(frames, [10, 20, 30, 40, 50], recorded=True)
        self.assertEqual([part.kind for part in result], ["pose", "no_body", "pose"])
        self.assertEqual((result[1].first_sample, result[1].last_sample, result[1].duration_ms), (2, 3, 70))
        self.assertEqual(result[1].body_identity, ())
        self.assertEqual(result[-1].start_ms, 100)

    def test_shared_image_identity_is_a_fallback_and_unreliable_samples_remain_separate(self):
        shared = object()
        frames = (Frame(None, 0, (Layer("body", shared),)), Frame(None, 1, (Layer("body", shared, 9),)),
                  Frame(None, 2, (Layer("body", None),)), Frame(None, 3, (Layer("body", None),)))
        result = build_segments(frames, [10, 20, 30, 40], recorded=True)
        self.assertEqual([(part.first_sample, part.last_sample) for part in result], [(0, 1), (2, 2), (3, 3)])
        self.assertEqual([part.kind for part in result[1:]], ["unverified_body", "unverified_body"])

    def test_ani_and_image_sheets_keep_every_source_frame_and_delay(self):
        frames = tuple(Frame(duration, index, (body(1),)) for index, duration in enumerate((80, 240, 0)))
        for image_sheet in (False, True):
            result = build_segments(frames, [80, 240, 0], image_sheet=image_sheet)
            self.assertEqual(len(result), 3)
            self.assertEqual([part.duration_ms for part in result], [80, 240, 0])
            self.assertEqual([part.start_ms for part in result], [0, 80, 320])
        self.assertEqual([frame.duration_ms for frame in frames], [80, 240, 0])

    def test_every_zero_duration_sample_is_an_independent_selectable_marker(self):
        frames = tuple(Frame(None, index, (body(1),)) for index in range(4))
        result = build_segments(frames, [5, 0, 5, 0], recorded=True)
        self.assertEqual(len(result), 4)
        self.assertEqual([part.start_ms for part in result], [0, 5, 5, 10])
        self.assertEqual(result[-1].first_sample, 3)
        self.assertEqual(result[-1].duration_ms, 0)
        self.assertEqual(segment_for_sample(result, 3), 3)

    def test_body_image_set_changes_when_one_reference_changes(self):
        frames = (Frame(None, 0, (body(1), body(2))),
                  Frame(None, 1, (body(2), body(1), body(2))),
                  Frame(None, 2, (body(1), body(3))))
        self.assertEqual([(part.first_sample, part.last_sample) for part in build_segments(frames, [10, 10, 10], recorded=True)],
                         [(0, 1), (2, 2)])


if __name__ == "__main__":
    unittest.main()
