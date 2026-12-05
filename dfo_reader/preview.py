"""Pixel-accurate, read-only drawing surface with one origin for the whole clip."""

from __future__ import annotations

from dataclasses import dataclass
from collections import OrderedDict
from io import BytesIO
import struct
from typing import Any, Callable, Iterable

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from .action_projects import layer_track_key as _source_layer_track_key


def value(item: Any, name: str, default: Any = None) -> Any:
    return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)


def layer_kind(layer: Any) -> str:
    kind = str(value(layer, "kind", "body")).lower()
    return {"clothing": "clothes", "effect": "effects", "skill": "effects"}.get(kind, kind)


def layer_track_key(layer: Any) -> str:
    return _source_layer_track_key(layer)


def display_duration_ms(frame: Any, fallback_ms: int = 100) -> int:
    """Keep source milliseconds first, then use an explicitly supplied preview delay."""
    duration = value(frame, "duration_ms")
    if duration is None:
        duration = value(frame, "preview_duration_ms")
    if duration is None:
        duration = fallback_ms
    return max(0, int(duration))


@dataclass(frozen=True)
class PreparedLayer:
    pixmap: QPixmap
    x: float
    y: float
    kind: str
    name: str
    transform: Any | None = None
    track_key: str = ""
    preview_composition: str = ""
    preview_geometry: str = ""


def _image_to_pixmap(source: Any) -> QPixmap:
    if isinstance(source, QPixmap):
        return source
    if isinstance(source, QImage):
        return QPixmap.fromImage(source)
    if callable(getattr(source, "read_bytes", None)) and value(source, "image_size") is not None:
        # Disk-backed sprites retain original encoded pixels. Only the current
        # visible frame is converted; the bounded GUI cache owns its decoded copy.
        source = source.read_bytes()
    if isinstance(source, (bytes, bytearray, memoryview)):
        pixmap = QPixmap()
        pixmap.loadFromData(bytes(source))
        return pixmap
    if hasattr(source, "convert") and hasattr(source, "tobytes"):
        rgba = source.convert("RGBA")
        raw = rgba.tobytes("raw", "RGBA")
        return QPixmap.fromImage(QImage(raw, rgba.width, rgba.height, rgba.width * 4,
                                      QImage.Format.Format_RGBA8888).copy())
    return QPixmap()


def _layer_rect(layer: Any) -> QRectF | None:
    source = value(layer, "image")
    if source is None:
        return None
    size = value(layer, "image_size")
    if size is None:
        if value(source, "image_size") is not None:
            size = value(source, "image_size")
        elif isinstance(source, (QImage, QPixmap)):
            size = source.width(), source.height()
        elif hasattr(source, "width") and hasattr(source, "height"):
            size = source.width, source.height
        elif isinstance(source, (bytes, bytearray, memoryview)):
            if bytes(source[:8]) == b"\x89PNG\r\n\x1a\n" and len(source) >= 24:
                size = struct.unpack(">II", source[16:24])
            else:
                from PIL import Image
                try:
                    with Image.open(BytesIO(bytes(source))) as image:
                        size = image.size
                except (OSError, ValueError):
                    return None
    if size is None or not size[0] or not size[1]:
        return None
    width, height = size
    x, y = float(value(layer, "x", 0)), float(value(layer, "y", 0))
    transform = value(layer, "render_transform")
    if transform is None:
        return QRectF(x, y, width, height)
    sx, sy = float(value(transform, "scale_x", 1.)), float(value(transform, "scale_y", 1.))
    ox, oy = float(value(transform, "offset_x", 0.)), float(value(transform, "offset_y", 0.))
    x1, x2 = x + ox * sx, x + (ox + width) * sx
    y1, y2 = y + oy * sy, y + (oy + height) * sy
    return QRectF(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))


def prepare_layers(frames: Iterable[Any], image_resolver: Callable[[Any], QPixmap] | None = None) -> tuple[tuple[PreparedLayer, ...], ...]:
    """Copy source pixels into GUI-owned images. This function runs on the GUI thread."""
    prepared = []
    pixmaps: dict[int, tuple[Any, QPixmap]] = {}
    for frame in frames:
        layers = []
        for layer in value(frame, "layers", ()):
            source = value(layer, "image")
            if source is None:
                continue
            cached = pixmaps.get(id(source))
            if cached is not None and cached[0] is source:
                pixmap = cached[1]
            else:
                pixmap = image_resolver(source) if image_resolver else _image_to_pixmap(source)
            if not pixmap.isNull():
                pixmaps[id(source)] = (source, pixmap)
                layers.append(PreparedLayer(pixmap, float(value(layer, "x", 0)),
                                            float(value(layer, "y", 0)), layer_kind(layer),
                                            str(value(layer, "name", "")), value(layer, "render_transform"), layer_track_key(layer),
                                            str(value(layer, "preview_composition", "")), str(value(layer, "preview_geometry", ""))))
        prepared.append(tuple(layers))
    return tuple(prepared)


class PreviewWidget(QWidget):
    """A frame never changes the canvas bounds or moves its shared reference origin."""

    framePainted = Signal()
    cameraChanged = Signal(float)
    imageReadError = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pixelPreview")
        self.setMinimumSize(360, 180)
        self._frames: tuple[Any, ...] = ()
        self._effect_composition = "rgba"
        self._hidden_tracks: frozenset[str] = frozenset()
        self._dark_background = False
        self._prepared_frame: tuple[PreparedLayer, ...] = ()
        self._kind_bounds: dict[str, QRectF] = {}
        self._character_bounds: QRectF | None = None
        self._character_kind_bounds: dict[str, QRectF] = {}
        self._alpha_bounds: dict[int, tuple[int, int, int, int] | None] = {}
        self._view_context: Any = None
        self._focus_visible = False
        self._focus_character = False
        self._bounds = QRectF(-128, -256, 256, 288)
        self._source_viewport: QRectF | None = None
        self._frame = 0
        self._zoom: float | None = None
        self._camera_center: QPointF | None = None
        self._pan_position: QPointF | None = None
        self._checker = True
        self._origin = True
        self._clothes = True
        self._effects = True
        self._scene = False
        self._message_title = "選擇資料來源"
        self._message_detail = "開啟遊戲資料夾後，選擇角色、職業與動作。"
        self._loading_text = ""
        self._has_pixels = False
        self._image_cache: OrderedDict[int, tuple[Any, QPixmap, int]] = OrderedDict()
        self._image_cache_bytes = 0
        self._image_cache_limit = 24 * 1024 * 1024
        self._image_cache_peak = 0
        self._image_decode_count = 0
        self._image_errors: set[int] = set()
        self._tint_cache: OrderedDict[tuple[int, int, int, int], tuple[QPixmap, int]] = OrderedDict()
        self._tint_cache_bytes = 0
        self._tint_cache_limit = 16 * 1024 * 1024
        self._checker_tile = QPixmap(32, 32)
        self._checker_tile.fill(QColor("#f9fafc"))
        tile_painter = QPainter(self._checker_tile)
        tile_painter.fillRect(16, 0, 16, 16, QColor("#e9eef4"))
        tile_painter.fillRect(0, 16, 16, 16, QColor("#e9eef4"))
        tile_painter.end()
        self.setAccessibleName("動畫預覽：以固定原點顯示原始像素")
        self.setToolTip("滑輪縮放 · 右鍵拖動整幅畫面 ·「適合視窗」重設視野")

    @property
    def scene_bounds(self) -> QRectF:
        return QRectF(self._bounds)

    @property
    def frame_index(self) -> int:
        return self._frame

    @property
    def has_pixels(self) -> bool:
        return self._has_pixels

    @property
    def has_manual_view(self) -> bool:
        return self._zoom is not None or self._camera_center is not None

    @property
    def camera_center(self) -> QPointF:
        return QPointF(self._camera_center if self._camera_center is not None else self._automatic_center())

    @property
    def character_bounds(self) -> QRectF | None:
        return QRectF(self._character_bounds) if self._character_bounds is not None else None

    def _automatic_center(self) -> QPointF:
        return (self._character_bounds.center() if (self._focus_character or self._focus_visible) and self._character_bounds is not None
                else self._bounds.center())

    @property
    def camera_scale(self) -> float:
        return self._scale()

    def set_clip(self, frames: Iterable[Any], source_viewport: tuple[int, int, int, int] | None = None,
                 *, focus_visible: bool = False, focus_character: bool = False, view_context: Any = None) -> None:
        previous_center = self._automatic_center()
        previous_context = self._view_context
        self._view_context = view_context
        self._frames = tuple(frames)
        self._prepared_frame = ()
        self._image_cache.clear()
        self._image_cache_bytes = 0
        self._image_cache_peak = 0
        self._image_decode_count = 0
        self._image_errors.clear()
        self._tint_cache.clear()
        self._tint_cache_bytes = 0
        self._frame = 0
        self._focus_visible = focus_visible
        self._focus_character = focus_character
        self._source_viewport = None
        if source_viewport is not None:
            left, top, right, bottom = source_viewport
            if right > left and bottom > top:
                self._source_viewport = QRectF(left, top, right - left, bottom - top)
        self._kind_bounds = {}
        self._character_kind_bounds = {}
        self._alpha_bounds.clear()
        self._has_pixels = False
        for frame in self._frames:
            for layer in value(frame, "layers", ()):
                rect = _layer_rect(layer)
                if rect is None or rect.isEmpty():
                    continue
                self._has_pixels = True
                if self._source_viewport is not None:
                    rect = rect.intersected(self._source_viewport)
                if rect.isEmpty():
                    continue
                transform = value(layer, "render_transform")
                if transform is not None and value(transform, "rgba", (255, 255, 255, 255))[3] <= 0:
                    continue
                kind = layer_kind(layer)
                self._kind_bounds[kind] = rect if kind not in self._kind_bounds else self._kind_bounds[kind].united(rect)
                if kind in ("body", "clothes"):
                    visible = self._character_rect(layer)
                    if visible is not None and self._source_viewport is not None:
                        visible = visible.intersected(self._source_viewport)
                    if visible is not None and not visible.isEmpty():
                        self._character_kind_bounds[kind] = (visible if kind not in self._character_kind_bounds
                                                             else self._character_kind_bounds[kind].united(visible))
        self._update_bounds()
        if (self._camera_center is not None and previous_context is not None
                and view_context is not None and previous_context != view_context):
            # A manual pan remains relative to the character when source coordinate
            # spaces change. Every original layer position stays untouched.
            self._camera_center += self._automatic_center() - previous_center
        self._prepare_current_frame()
        self.update()

    def _update_bounds(self) -> None:
        self._character_bounds = None
        for kind in ("body", "clothes"):
            rect = self._character_kind_bounds.get(kind)
            if rect is not None:
                self._character_bounds = (QRectF(rect) if self._character_bounds is None
                                          else self._character_bounds.united(rect))
        if self._source_viewport is not None and (not self._focus_visible or self._scene):
            self._bounds = QRectF(self._source_viewport)
        else:
            bounds: QRectF | None = None
            for kind, rect in self._kind_bounds.items():
                if self._source_viewport is not None and self._focus_visible:
                    if kind in ("scene", "interface") or (kind == "effects" and not self._effects):
                        continue
                bounds = rect if bounds is None else bounds.united(rect)
            if bounds is not None:
                self._bounds = bounds if self._source_viewport is not None else bounds.united(QRectF(-1, -1, 2, 2))
            else:
                self._bounds = QRectF(self._source_viewport) if self._source_viewport is not None else QRectF(-128, -256, 256, 288)

    def _cached_pixmap(self, source: Any) -> QPixmap:
        key = id(source)
        cached = self._image_cache.pop(key, None)
        if cached is not None and cached[0] is source:
            self._image_cache[key] = cached
            return cached[1]
        try:
            pixmap = _image_to_pixmap(source)
        except (OSError, ValueError, RuntimeError) as exc:
            pixmap = QPixmap()
            if key not in self._image_errors:
                self._image_errors.add(key)
                self.imageReadError.emit(str(exc) or "圖片快取目前無法讀取。")
        if pixmap.isNull() and key not in self._image_errors:
            self._image_errors.add(key)
            self.imageReadError.emit("圖片資料無法解碼，原始來源與時間位置保留。")
        self._image_decode_count += 1
        if not pixmap.isNull():
            memory = pixmap.width() * pixmap.height() * 4
            if memory <= self._image_cache_limit:
                while self._image_cache and self._image_cache_bytes + memory > self._image_cache_limit:
                    _old_key, (_old_source, _old_pixmap, old_size) = self._image_cache.popitem(last=False)
                    self._image_cache_bytes -= old_size
                self._image_cache[key] = (source, pixmap, memory)
                self._image_cache_bytes += memory
                self._image_cache_peak = max(self._image_cache_peak, self._image_cache_bytes)
        return pixmap

    def set_cache_budget(self, total_bytes: int) -> None:
        """Bound retained GUI copies; the displayed frame remains independently owned."""
        total = max(0, min(40 * 1024 * 1024, int(total_bytes)))
        self._image_cache_limit = total * 3 // 5
        self._tint_cache_limit = total - self._image_cache_limit
        while self._image_cache and self._image_cache_bytes > self._image_cache_limit:
            _key, (_source, _pixmap, size) = self._image_cache.popitem(last=False)
            self._image_cache_bytes -= size
        while self._tint_cache and self._tint_cache_bytes > self._tint_cache_limit:
            _key, (_pixmap, size) = self._tint_cache.popitem(last=False)
            self._tint_cache_bytes -= size

    def _prepare_current_frame(self) -> None:
        self._prepared_frame = ()
        if not self._frames:
            return
        visible = []
        for layer in value(self._frames[self._frame], "layers", ()):
            if layer_track_key(layer) in self._hidden_tracks:
                continue
            kind = layer_kind(layer)
            if (kind == "clothes" and not self._clothes) or (kind == "effects" and not self._effects):
                continue
            if kind in ("scene", "interface") and not self._scene:
                continue
            transform = value(layer, "render_transform")
            if transform is not None and value(transform, "rgba", (255, 255, 255, 255))[3] <= 0:
                continue
            if self._source_viewport is not None:
                rect = _layer_rect(layer)
                if rect is not None and not rect.intersects(self._source_viewport):
                    continue
            visible.append(layer)
        self._prepared_frame = prepare_layers(({"layers": visible},), self._cached_pixmap)[0]

    def set_frame(self, index: int) -> None:
        selected = max(0, min(index, len(self._frames) - 1))
        if selected != self._frame:
            self._frame = selected
            self._prepare_current_frame()
            self.update()

    def set_zoom(self, factor: float | None) -> None:
        self._zoom = None if factor is None else max(.05, min(32., float(factor)))
        center = self._current_character_center() if self._focus_character or self._focus_visible else self._automatic_center()
        self._camera_center = None if factor is None else QPointF(center)
        self.update()

    def _current_character_center(self) -> QPointF:
        bounds: QRectF | None = None
        if self._frames:
            for layer in value(self._frames[self._frame], "layers", ()):
                if layer_kind(layer) not in ("body", "clothes"):
                    continue
                transform = value(layer, "render_transform")
                if transform is not None and value(transform, "rgba", (255, 255, 255, 255))[3] <= 0:
                    continue
                rect = self._character_rect(layer)
                if rect is not None and self._source_viewport is not None:
                    rect = rect.intersected(self._source_viewport)
                if rect is not None and not rect.isEmpty():
                    bounds = rect if bounds is None else bounds.united(rect)
        return bounds.center() if bounds is not None else self._automatic_center()

    def _character_rect(self, layer: Any) -> QRectF | None:
        """Bound source character pixels, excluding transparent canvas margins.

        Only the camera uses these alpha bounds. Source image sizes, crop offsets,
        transforms and the scene viewport keep their original values.
        """
        source = value(layer, "image")
        if source is None:
            return None
        key = id(source)
        if key not in self._alpha_bounds and hasattr(source, "alpha_bounds"):
            # The worker records this small camera-only summary while staging
            # the original PNG. A transparent sprite has an explicit None bbox.
            self._alpha_bounds[key] = source.alpha_bounds
        if key not in self._alpha_bounds:
            try:
                from PIL import Image
                if isinstance(source, (QImage, QPixmap)):
                    qimage = source.toImage() if isinstance(source, QPixmap) else source
                    qimage = qimage.convertToFormat(QImage.Format.Format_RGBA8888)
                    pixels = Image.frombytes("RGBA", (qimage.width(), qimage.height()), bytes(qimage.bits()),
                                             "raw", "RGBA", qimage.bytesPerLine())
                elif isinstance(source, (bytes, bytearray, memoryview)) or (
                        callable(getattr(source, "read_bytes", None)) and value(source, "image_size") is not None):
                    encoded_bytes = source.read_bytes() if callable(getattr(source, "read_bytes", None)) else bytes(source)
                    with Image.open(BytesIO(encoded_bytes)) as encoded:
                        pixels = encoded.convert("RGBA")
                else:
                    pixels = source.convert("RGBA")
                self._alpha_bounds[key] = pixels.getchannel("A").getbbox()
            except (AttributeError, OSError, TypeError, ValueError, RuntimeError):
                rect = _layer_rect(layer)
                return rect
        bounds = self._alpha_bounds[key]
        if bounds is None:
            return None
        left, top, right, bottom = bounds
        x, y = float(value(layer, "x", 0)), float(value(layer, "y", 0))
        transform = value(layer, "render_transform")
        if transform is None:
            return QRectF(x + left, y + top, right - left, bottom - top)
        sx, sy = float(value(transform, "scale_x", 1.)), float(value(transform, "scale_y", 1.))
        ox, oy = float(value(transform, "offset_x", 0.)), float(value(transform, "offset_y", 0.))
        x1, x2 = x + (ox + left) * sx, x + (ox + right) * sx
        y1, y2 = y + (oy + top) * sy, y + (oy + bottom) * sy
        return QRectF(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))

    def freeze_view(self) -> None:
        """Keep one view transform while browsing independent source slices."""
        self._zoom = self._scale()
        self._camera_center = self.camera_center
        self.cameraChanged.emit(self._zoom)

    def set_checker(self, enabled: bool) -> None:
        self._checker = enabled
        self.update()

    def set_effect_composition(self, mode: str) -> None:
        if mode not in ("rgba", "screen"):
            raise ValueError("Unknown effect preview composition")
        self._effect_composition = mode
        self.update()

    def set_hidden_tracks(self, tracks: Iterable[str]) -> None:
        selected = frozenset(str(track) for track in tracks)
        if selected != self._hidden_tracks:
            self._hidden_tracks = selected
            self._prepare_current_frame()
            self.update()

    def set_dark_background(self, enabled: bool) -> None:
        self._dark_background = bool(enabled)
        self._checker_tile.fill(QColor("#263445" if enabled else "#f9fafc"))
        painter = QPainter(self._checker_tile)
        color = QColor("#1c2938" if enabled else "#e9eef4")
        painter.fillRect(16, 0, 16, 16, color)
        painter.fillRect(0, 16, 16, 16, color)
        painter.end()
        self.update()

    def set_origin(self, enabled: bool) -> None:
        self._origin = enabled
        self.update()

    def set_layers(self, clothes: bool, effects: bool, scene: bool = False) -> None:
        if (clothes, effects, scene) != (self._clothes, self._effects, self._scene):
            self._clothes, self._effects, self._scene = clothes, effects, scene
            self._update_bounds()
            self._prepare_current_frame()
            self.update()

    def set_message(self, title: str, detail: str = "", *, clear: bool = True) -> None:
        self._message_title, self._message_detail = title, detail
        if clear:
            self._frames = ()
            self._prepared_frame = ()
            self._image_cache.clear()
            self._image_cache_bytes = 0
            self._tint_cache.clear()
            self._tint_cache_bytes = 0
            self._has_pixels = False
        self.update()

    def set_loading_info(self, text: str) -> None:
        self._loading_text = str(text)
        self.update()

    def _draw_loading_info(self, painter: QPainter) -> None:
        if self._loading_text:
            painter.setPen(QColor("#8092a5"))
            painter.drawText(QRectF(16, self.height() - 52, max(1, self.width() - 32), 20),
                             Qt.AlignmentFlag.AlignRight, self._loading_text)

    def _scale(self) -> float:
        if self._zoom is not None:
            return self._zoom
        usable_w, usable_h = max(1, self.width() - 112), max(1, self.height() - 92)
        fit = self._character_bounds if (self._focus_character or self._focus_visible) and self._character_bounds is not None else self._bounds
        factor = min(usable_w / max(1, fit.width()), usable_h / max(1, fit.height()), 8.0)
        # Integer magnification retains crisp source pixels; downscaling can be fractional.
        return float(max(1, int(factor))) if factor >= 1 else max(.05, factor)

    def scene_origin(self) -> QPointF:
        scale = self._scale()
        center = self.camera_center
        return QPointF(self.width() / 2 - center.x() * scale,
                       self.height() / 2 - center.y() * scale)

    def wheelEvent(self, event: Any) -> None:
        if not self._has_pixels:
            event.ignore()
            return
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta:
            event.ignore()
            return
        old_scale = self._scale()
        anchor = event.position()
        world = (anchor - self.scene_origin()) / old_scale
        self._zoom = max(.05, min(32., old_scale * 1.2 ** (delta / 120)))
        screen_offset = anchor - QPointF(self.width() / 2, self.height() / 2)
        self._camera_center = world - screen_offset / self._zoom
        self.cameraChanged.emit(self._zoom)
        self.update()
        event.accept()

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.RightButton and self._has_pixels:
            self._zoom = self._scale()
            self._camera_center = self.camera_center
            self._pan_position = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        if self._pan_position is not None and event.buttons() & Qt.MouseButton.RightButton:
            delta = event.position() - self._pan_position
            self._camera_center = self.camera_center - delta / self._scale()
            self._pan_position = event.position()
            self.cameraChanged.emit(self._scale())
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.RightButton and self._pan_position is not None:
            self._pan_position = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: Any) -> None:
        event.accept()

    def _tinted_pixmap(self, pixmap: QPixmap, rgba: tuple[int, int, int, int]) -> QPixmap:
        rgb = tuple(max(0, min(255, int(channel))) for channel in rgba[:3])
        if rgb == (255, 255, 255):
            return pixmap
        key = (pixmap.cacheKey(), *rgb)
        cached = self._tint_cache.pop(key, None)
        if cached is not None:
            self._tint_cache[key] = cached
            return cached[0]
        # Tint the small original crop; never allocate an enlarged replay image.
        # Alpha is applied separately by QPainter and does not multiply this cache.
        from PIL import Image, ImageChops
        image = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        original = Image.frombytes("RGBA", (image.width(), image.height()), bytes(image.bits()))
        tinted = ImageChops.multiply(original, Image.new("RGBA", original.size, (*rgb, 255)))
        raw = tinted.tobytes("raw", "RGBA")
        result = QPixmap.fromImage(QImage(raw, tinted.width, tinted.height, tinted.width * 4,
                                        QImage.Format.Format_RGBA8888).copy())
        memory = tinted.width * tinted.height * 4
        if memory <= self._tint_cache_limit:
            while self._tint_cache and self._tint_cache_bytes + memory > self._tint_cache_limit:
                _old_key, (_old_pixmap, old_size) = self._tint_cache.popitem(last=False)
                self._tint_cache_bytes -= old_size
            self._tint_cache[key] = (result, memory)
            self._tint_cache_bytes += memory
        return result

    def _draw_transformed(self, painter: QPainter, layer: PreparedLayer) -> None:
        transform = layer.transform
        rgba = value(transform, "rgba", (255, 255, 255, 255))
        sx, sy = float(value(transform, "scale_x", 1.)), float(value(transform, "scale_y", 1.))
        ox, oy = float(value(transform, "offset_x", 0.)), float(value(transform, "offset_y", 0.))
        painter.translate(layer.x, layer.y)
        painter.setOpacity(max(0., min(1., rgba[3] / 255.)))
        pixmap = self._tinted_pixmap(layer.pixmap, rgba)
        if layer.preview_geometry in ("quadrants_xy", "halves_x") and self._effect_composition == "screen":
            # The service pins these partial textures by path, raw pixels,
            # crop/pivot, mode and rotation. This is a scoped reconstruction
            # preview, not a universal interpretation of the original enum.
            # Disjoint half planes prevent the source axis pixels accumulating
            # opacity twice where the reflected copies meet.
            limit = max(self.width() / self._scale(), self.height() / self._scale(),
                        (abs(ox) + pixmap.width()) * abs(sx), (abs(oy) + pixmap.height()) * abs(sy), 1) * 4
            quadrants = layer.preview_geometry == "quadrants_xy"
            copies = ((1, 1), (-1, 1), (1, -1), (-1, -1)) if quadrants else ((1, 1), (-1, 1))
            for reflect_x, reflect_y in copies:
                painter.save()
                painter.setClipRect(QRectF(-limit if reflect_x > 0 else 0,
                                          -limit if reflect_y > 0 or not quadrants else 0,
                                          limit, limit if quadrants else limit * 2), Qt.ClipOperation.IntersectClip)
                painter.scale(sx * reflect_x, sy * reflect_y)
                painter.drawPixmap(QPointF(ox, oy), pixmap)
                painter.restore()
        else:
            painter.scale(sx, sy)
            painter.drawPixmap(QPointF(ox, oy), pixmap)

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#263445" if self._dark_background else "#f9fafc"))
        if self._checker:
            painter.drawTiledPixmap(self.rect(), self._checker_tile)
        if not self._has_pixels:
            painter.setPen(QColor("#4c637a"))
            font = QFont(self.font())
            font.setPointSize(16)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            title_rect = QRectF(40, self.height() / 2 - 42, self.width() - 80, 40)
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignCenter, self._message_title)
            font.setPointSize(10)
            font.setWeight(QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(QColor("#7a8da0"))
            painter.drawText(QRectF(55, self.height() / 2 + 4, self.width() - 110, 86),
                             Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                             self._message_detail)
            self._draw_loading_info(painter)
            return
        origin, scale = self.scene_origin(), self._scale()
        if self._origin:
            painter.setPen(QPen(QColor("#bcc8d4"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(0, origin.y()), QPointF(self.width(), origin.y()))
            painter.drawLine(QPointF(origin.x(), 0), QPointF(origin.x(), self.height()))
        painter.save()
        painter.translate(origin)
        painter.scale(scale, scale)
        if self._source_viewport is not None:
            painter.setClipRect(self._source_viewport, Qt.ClipOperation.IntersectClip)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        if self._frames:
            for layer in self._prepared_frame:
                if layer.kind == "clothes" and not self._clothes:
                    continue
                if layer.kind == "effects" and not self._effects:
                    continue
                painter.save()
                if (layer.kind == "effects" or layer.preview_composition == "glow") and self._effect_composition == "screen":
                    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
                if layer.transform is None:
                    painter.drawPixmap(QPointF(layer.x, layer.y), layer.pixmap)
                else:
                    transform = layer.transform
                    rgba = value(transform, "rgba", (255, 255, 255, 255))
                    if rgba[3] <= 0:
                        painter.restore()
                        continue
                    self._draw_transformed(painter, layer)
                painter.restore()
        painter.restore()
        if self._origin:
            painter.setPen(QPen(QColor("#8398ac"), 1.0))
            painter.drawLine(origin + QPointF(-5, 0), origin + QPointF(5, 0))
            painter.drawLine(origin + QPointF(0, -5), origin + QPointF(0, 5))
        painter.setPen(QColor("#8092a5"))
        view_label = ("固定視角" if self.has_manual_view else "人物置中") if (self._focus_character or self._focus_visible) and self._character_bounds is not None else (
            "來源共用視野" if self._source_viewport is not None else "固定視角")
        painter.drawText(QRectF(16, self.height() - 30, self.width() - 32, 20),
                         Qt.AlignmentFlag.AlignRight,
                         f"{scale * 100:g}%  ·  {view_label}  ·  原始像素")
        self._draw_loading_info(painter)
        painter.end()
        if self._prepared_frame:
            self.framePainted.emit()
