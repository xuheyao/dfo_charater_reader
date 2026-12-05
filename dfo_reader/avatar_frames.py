"""Exact native evidence for a recorded garment held at another pose index.

No bitmap similarity, neighbouring-index assumption or actor transform is used.
Both frames belong to the same original IMG and its shared palette/sprite data.
"""


def native_frame_equivalence(image, recorded_index, body_index, read_payload, *, max_payload_bytes=8 * 1024 * 1024):
    """Return the exact equivalence method, or an empty string when unproved."""
    if not 0 <= recorded_index < image.frame_count or not 0 <= body_index < image.frame_count:
        return ""
    recorded, body = image.frame_info(recorded_index), image.frame_info(body_index)
    if recorded.index == body.index:
        return "native_img_link"
    fields = ("format", "compression", "width", "height", "x", "y", "canvas_width", "canvas_height",
              "stored_size", "sprite_index", "crop", "rotation")
    if any(getattr(recorded, field) != getattr(body, field) for field in fields):
        return ""
    size = recorded.stored_size
    if size > max_payload_bytes:
        return ""
    if not size or recorded.data_offset == body.data_offset:
        return "same_native_frame_storage"
    for offset in range(0, size, 64 * 1024):
        count = min(64 * 1024, size - offset)
        first = read_payload(recorded.data_offset + offset, count)
        second = read_payload(body.data_offset + offset, count)
        if len(first) != count or len(second) != count or first != second:
            return ""
    return "identical_encoded_native_frames"
