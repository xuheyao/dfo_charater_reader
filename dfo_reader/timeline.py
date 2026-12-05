"""Continuous time ruler with exact duration widths and independent selection."""

from __future__ import annotations

from bisect import bisect_right
import math
from typing import Any, Iterable

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractScrollArea, QWidget

from .keyframes import TimeSegment, build_segments, segment_for_sample
from .preview import display_duration_ms, layer_kind, layer_track_key, value


class TimelineWidget(QAbstractScrollArea):
    frameSelected = Signal(int)
    timeSelected = Signal(float)
    selectionChanged = Signal(object)
    trackVisibilityChanged = Signal(object)
    GUTTER = 160
    EDGE = 11
    RULER = 32
    KEY_Y = 47
    BAR_Y = 65
    BAR_H = 28
    TRACKS_TOP = 104
    TRACK_HEIGHT = 24
    GROUP_LABELS = {"body": "身體", "clothes": "服裝／武器", "effects": "技能特效", "scene": "場景", "interface": "介面", "other": "其他"}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("frameTimeline")
        self.setFrameShape(QAbstractScrollArea.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setFixedHeight(238)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewport().setMouseTracking(True)
        self.setAccessibleName("時間尺、姿勢關鍵點與持續時間；拖曳時間尺定位，不修改來源")
        self._frames: tuple[Any, ...] = ()
        self._layer_tracks: dict[str, dict[str, Any]] = {}
        self._track_groups: dict[str, list[str]] = {}
        self._collapsed_groups: set[str] = {"clothes", "effects", "scene", "interface", "other"}
        self._hidden_tracks: set[str] = set()
        self._global_kind_visible = {"clothes": True, "effects": True}
        self._durations: list[int] = []
        self._starts_ms: list[int] = []
        self._segments: tuple[TimeSegment, ...] = ()
        self._total_ms = 0
        self._position = 0
        self._within_ms = 0.
        self._absolute_ms = 0.
        self._zoom = 1.
        self._pixels_per_ms = 1.
        self._preview_only = False
        self._image_sheet = False
        self._recorded = False
        self._converted_ticks = False
        self._dragging_time = False
        self._selected_indices: set[int] = set()
        self._explicit_selection = False
        self._selection_anchor = 0
        self._editable = False
        self._empty_message = "選擇資源後，可查看時間、關鍵點與持續時間。"
        self.horizontalScrollBar().valueChanged.connect(lambda: self.viewport().update())
        self.verticalScrollBar().valueChanged.connect(lambda: self.viewport().update())

    @property
    def layer_tracks(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._layer_tracks.values())

    @property
    def hidden_tracks(self) -> tuple[str, ...]:
        return tuple(sorted(self._hidden_tracks))

    @property
    def track_rows(self) -> tuple[tuple[str, str], ...]:
        result = []
        for group, keys in self._track_groups.items():
            result.append(("group", group))
            if group not in self._collapsed_groups:
                result.extend(("track", key) for key in keys)
        return tuple(result)

    def set_group_collapsed(self, group: str, collapsed: bool) -> None:
        if collapsed:
            self._collapsed_groups.add(group)
        else:
            self._collapsed_groups.discard(group)
        self._recalculate()

    def set_track_visible(self, key: str, visible: bool) -> None:
        if key not in self._layer_tracks:
            return
        if visible:
            self._hidden_tracks.discard(key)
        else:
            self._hidden_tracks.add(key)
        self.trackVisibilityChanged.emit(self.hidden_tracks)
        self.viewport().update()

    def set_group_visible(self, group: str, visible: bool) -> None:
        keys = self._track_groups.get(group, ())
        if visible:
            self._hidden_tracks.difference_update(keys)
        else:
            self._hidden_tracks.update(keys)
        self.trackVisibilityChanged.emit(self.hidden_tracks)
        self.viewport().update()

    def _build_layer_tracks(self) -> None:
        self._layer_tracks = {}
        for sample, frame in enumerate(self._frames):
            present: dict[str, list[Any]] = {}
            for layer in value(frame, "layers", ()):
                key = layer_track_key(layer)
                present.setdefault(key, []).append(layer)
            for key, layers in present.items():
                layer = layers[0]
                kind = layer_kind(layer)
                kind = kind if kind in self.GROUP_LABELS else "other"
                track = self._layer_tracks.setdefault(key, {"key": key, "kind": kind,
                    "label": str(value(layer, "name", "來源圖層")),
                    "source": str(value(layer, "source", "")).split("#IMG", 1)[0], "samples": []})
                track["samples"].append((sample, tuple(str(value(draw, "source", "")) for draw in layers)))
        self._track_groups = {kind: [key for key, track in self._layer_tracks.items() if track["kind"] == kind]
                              for kind in self.GROUP_LABELS}
        self._track_groups = {kind: keys for kind, keys in self._track_groups.items() if keys}
        self._hidden_tracks.intersection_update(self._layer_tracks)
        self.trackVisibilityChanged.emit(self.hidden_tracks)

    def _track_row_at(self, y: float) -> tuple[str, str] | None:
        if y < self.TRACKS_TOP:
            return None
        index = int((y - self.TRACKS_TOP + self.verticalScrollBar().value()) // self.TRACK_HEIGHT)
        rows = self.track_rows
        return rows[index] if 0 <= index < len(rows) else None

    @property
    def frame_index(self) -> int:
        return self._position

    @property
    def frame_boundaries(self) -> tuple[float, ...]:
        return tuple(time * self._pixels_per_ms for time in (*self._starts_ms, self._total_ms))

    @property
    def pixels_per_ms(self) -> float:
        return self._pixels_per_ms

    @property
    def segments(self) -> tuple[TimeSegment, ...]:
        return self._segments

    @property
    def selected_segment_index(self) -> int:
        return segment_for_sample(self._segments, self._position)

    @property
    def selected_segment(self) -> TimeSegment | None:
        index = self.selected_segment_index
        return self._segments[index] if index >= 0 else None

    @property
    def playhead_time_ms(self) -> float:
        return self._absolute_ms

    @property
    def selected_segment_indices(self) -> tuple[int, ...]:
        return tuple(sorted(self._selected_indices))

    @property
    def has_explicit_selection(self) -> bool:
        return self._explicit_selection

    def set_selection(self, indices: Iterable[int], *, anchor: int | None = None, explicit: bool = True) -> None:
        if explicit:
            self._explicit_selection = True
        selected = {int(index) for index in indices if 0 <= int(index) < len(self._segments)}
        if anchor is not None:
            self._selection_anchor = max(0, min(anchor, len(self._segments) - 1))
        if selected != self._selected_indices:
            self._selected_indices = selected
            self.selectionChanged.emit(self.selected_segment_indices)
            self.viewport().update()

    def set_editable(self, editable: bool) -> None:
        self._editable = bool(editable)
        self.viewport().update()

    def set_clip(self, frames: Iterable[Any], *, preview_only: bool = False,
                 preview_frame_ms: int = 100, image_sheet: bool = False,
                 frame_label: str | None = None, recorded: bool = False) -> None:
        self._frames = tuple(frames)
        self._preview_only, self._image_sheet, self._recorded = preview_only, image_sheet, recorded
        self._converted_ticks = recorded and preview_only and any(
            value(frame, "preview_duration_ms") is not None for frame in self._frames)
        self._durations = [display_duration_ms(frame, preview_frame_ms) for frame in self._frames]
        self._starts_ms = []
        self._total_ms = 0
        for duration in self._durations:
            self._starts_ms.append(self._total_ms)
            self._total_ms += duration
        self._segments = build_segments(self._frames, self._durations, recorded=recorded, image_sheet=image_sheet)
        self._build_layer_tracks()
        self._selected_indices = {0} if self._segments else set()
        self._explicit_selection = False
        self._selection_anchor = 0
        self._position = 0
        self._within_ms = self._absolute_ms = 0.
        self._zoom = 1.
        self.horizontalScrollBar().setValue(0)
        self._recalculate()
        self.selectionChanged.emit(self.selected_segment_indices)

    def set_scale(self, percent: int) -> None:
        self._zoom = max(.01, percent / 100)
        self._recalculate()
        self.ensure_frame_visible(self._position)

    def _recalculate(self) -> None:
        available = max(1, self.viewport().width() - self.GUTTER - 2 * self.EDGE)
        self._pixels_per_ms = available / self._total_ms * self._zoom if self._total_ms else self._zoom
        content_width = available * self._zoom + 2 * self.EDGE if self._total_ms else 2 * self.EDGE
        visible_width = max(1, self.viewport().width() - self.GUTTER)
        self.horizontalScrollBar().setRange(0, max(0, math.ceil(content_width - visible_width)))
        self.horizontalScrollBar().setPageStep(visible_width)
        track_height = len(self.track_rows) * self.TRACK_HEIGHT
        available_height = max(1, self.viewport().height() - self.TRACKS_TOP)
        self.verticalScrollBar().setRange(0, max(0, track_height - available_height))
        self.verticalScrollBar().setPageStep(available_height)
        self.viewport().update()

    def x_at_time(self, time_ms: float) -> float:
        return self.GUTTER + self.EDGE + time_ms * self._pixels_per_ms - self.horizontalScrollBar().value()

    def time_at_x(self, x: float) -> float:
        position = (x - self.GUTTER - self.EDGE + self.horizontalScrollBar().value()) / self._pixels_per_ms
        return max(0., min(float(self._total_ms), position))

    def segment_rect(self, index: int) -> QRectF:
        segment = self._segments[index]
        return QRectF(self.x_at_time(segment.start_ms), self.BAR_Y,
                      segment.duration_ms * self._pixels_per_ms, self.BAR_H)

    def set_position(self, index: int, within_ms: float = 0, *, reveal: bool = False) -> None:
        self._position = max(0, min(index, len(self._frames) - 1))
        self._within_ms = max(0., within_ms)
        if self._frames:
            self._absolute_ms = self._starts_ms[self._position] + min(self._durations[self._position], self._within_ms)
        else:
            self._absolute_ms = 0.
        if reveal:
            self.ensure_frame_visible(self._position)
        self.viewport().update()

    def set_layer_visibility(self, clothes: bool, effects: bool) -> None:
        self._global_kind_visible = {"clothes": clothes, "effects": effects}
        self.viewport().update()

    def set_empty_message(self, message: str) -> None:
        self._empty_message = message
        self.viewport().update()

    def ensure_frame_visible(self, index: int) -> None:
        if not self._frames:
            return
        time_ms = self._absolute_ms if index == self._position else self._starts_ms[index]
        x = self.EDGE + time_ms * self._pixels_per_ms
        scroll = self.horizontalScrollBar()
        width = self.viewport().width() - self.GUTTER
        if x < scroll.value() + 5:
            scroll.setValue(max(0, math.floor(x - self.EDGE)))
        elif x > scroll.value() + width - 5:
            scroll.setValue(math.ceil(x - width + self.EDGE))

    def frame_at(self, x: float) -> int | None:
        if not self._frames or x < self.GUTTER:
            return None
        return min(len(self._frames) - 1, max(0, bisect_right(self._starts_ms, self.time_at_x(x)) - 1))

    def _marker_at(self, x: float, y: float) -> int | None:
        if abs(y - self.KEY_Y) > 8:
            return None
        distances = [(abs(self.x_at_time(segment.start_ms) - x), index)
                     for index, segment in enumerate(self._segments)]
        if not distances or min(distances)[0] > 7:
            return None
        nearest = min(distance for distance, _index in distances)
        matches = [index for distance, index in distances if distance <= nearest + .25]
        current = self.selected_segment_index
        if len(matches) > 1 and current in matches:
            return matches[(matches.index(current) + 1) % len(matches)]
        return matches[0]

    def _unit(self) -> str:
        return "ms*" if self._converted_ticks else "ms"

    def _label(self, index: int) -> str:
        segment = self._segments[index]
        if self._editable:
            image_index = value(self._frames[segment.first_sample], "image_index")
            return f"段 {index + 1} · IMG #{image_index}" if image_index is not None else f"段 {index + 1} · 空段"
        if segment.kind == "no_body":
            return "無身體圖"
        if segment.kind == "unverified_body":
            return "身體身份未核實取樣"
        if self._recorded:
            return f"姿勢段 {index + 1}"
        if self._image_sheet:
            return f"圖片 {segment.first_sample + 1}"
        source = value(self._frames[segment.first_sample], "source_index", segment.first_sample)
        return f"來源幀 #{source}"

    def segment_info(self, index: int | None = None) -> tuple[str, str]:
        index = self.selected_segment_index if index is None else index
        if not 0 <= index < len(self._segments):
            return "", ""
        segment = self._segments[index]
        prefix = "預覽換算 " if self._converted_ticks else ("預覽 " if self._preview_only else "")
        first = (f"{prefix}起始 {segment.start_ms:,} {self._unit()}    "
                 f"持續 {segment.duration_ms:,} {self._unit()}    結束 {segment.end_ms:,} {self._unit()}")
        second = (f"{self._label(index)}  ·  本機段索引 {index}" if self._editable else
                  f"{self._label(index)}  ·  原樣本索引 {segment.first_sample}–{segment.last_sample} （{segment.sample_count} 個）")
        if len(self._selected_indices) > 1:
            second = f"已選 {len(self._selected_indices)} 段  ·  Ctrl 增減選取 / Shift 範圍選取  ·  " + second
        if not segment.duration_ms:
            second += "  ·  0 時長取樣"
        return first, second

    def mousePressEvent(self, event: Any) -> None:
        row = self._track_row_at(event.position().y())
        if event.button() == Qt.MouseButton.LeftButton and row and event.position().x() < self.GUTTER:
            row_type, key = row
            if row_type == "group" and event.position().x() < 26:
                self.set_group_collapsed(key, key not in self._collapsed_groups)
            elif row_type == "group":
                self.set_group_visible(key, all(track in self._hidden_tracks for track in self._track_groups[key]))
            else:
                self.set_track_visible(key, key in self._hidden_tracks)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._frames and event.position().x() >= self.GUTTER:
            marker = self._marker_at(event.position().x(), event.position().y())
            if marker is None and self.BAR_Y <= event.position().y() <= self.BAR_Y + self.BAR_H:
                frame = self.frame_at(event.position().x())
                marker = segment_for_sample(self._segments, frame if frame is not None else 0)
            if marker is not None:
                modifiers = event.modifiers()
                if modifiers & Qt.KeyboardModifier.ShiftModifier:
                    selected = set(range(min(self._selection_anchor, marker), max(self._selection_anchor, marker) + 1))
                    if modifiers & Qt.KeyboardModifier.ControlModifier:
                        selected |= self._selected_indices
                    self.set_selection(selected)
                elif modifiers & Qt.KeyboardModifier.ControlModifier:
                    selected = set(self._selected_indices)
                    selected.symmetric_difference_update((marker,))
                    self.set_selection(selected, anchor=marker)
                else:
                    self.set_selection((marker,), anchor=marker)
                self.frameSelected.emit(self._segments[marker].first_sample)
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                event.accept()
                return
            self._dragging_time = True
            self.timeSelected.emit(self.time_at_x(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        if self._dragging_time and event.buttons() & Qt.MouseButton.LeftButton:
            self.timeSelected.emit(self.time_at_x(event.position().x()))
            event.accept()
            return
        row = self._track_row_at(event.position().y())
        if row:
            row_type, key = row
            if row_type == "track":
                track = self._layer_tracks[key]
                self.viewport().setToolTip(track["label"] + "\n" + track["source"] + "\n同一時間尺上的來源圖層；隱藏只改預覽。")
            else:
                self.viewport().setToolTip("左側箭頭收合／展開；方框顯示／隱藏整組。")
        elif self._segments and event.position().x() >= self.GUTTER:
            marker = self._marker_at(event.position().x(), event.position().y())
            index = marker if marker is not None else segment_for_sample(self._segments, self.frame_at(event.position().x()) or 0)
            self.viewport().setToolTip("\n".join(self.segment_info(index)))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:
        if self._dragging_time and event.button() == Qt.MouseButton.LeftButton:
            self._dragging_time = False
            self.timeSelected.emit(self.time_at_x(event.position().x()))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: Any) -> None:
        delta = event.angleDelta().x() or event.angleDelta().y()
        scroll = self.horizontalScrollBar() if event.angleDelta().x() or event.modifiers() & Qt.KeyboardModifier.ShiftModifier or not self.verticalScrollBar().maximum() else self.verticalScrollBar()
        scroll.setValue(scroll.value() - delta)
        event.accept()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._recalculate()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self.viewport().update()

    @staticmethod
    def _time_text(time_ms: float) -> str:
        return f"{time_ms / 1000:g} s" if abs(time_ms) >= 1000 else f"{time_ms:g} ms"

    def _tick_step(self) -> float:
        target = 90 / max(self._pixels_per_ms, 1e-12)
        power = 10 ** math.floor(math.log10(max(target, 1e-9)))
        return next(number * power for number in (1, 2, 5, 10) if number * power >= target)

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self.viewport())
        painter.fillRect(self.viewport().rect(), QColor("#fbfcfe"))
        width, height = self.viewport().width(), self.viewport().height()
        font = QFont(self.font()); font.setPointSize(9); painter.setFont(font)
        painter.save()
        painter.setClipRect(self.GUTTER, 0, max(0, width - self.GUTTER), height)
        if self._frames:
            step = self._tick_step()
            start = max(0., math.floor(self.time_at_x(self.GUTTER) / step) * step)
            stop = min(self._total_ms, self.time_at_x(width) + step)
            tick = start
            while tick <= stop + 1e-9:
                x = self.x_at_time(tick)
                painter.setPen(QColor("#e3eaf1")); painter.drawLine(QPointF(x, 25), QPointF(x, self.BAR_Y + self.BAR_H))
                painter.setPen(QColor("#71869b"))
                painter.drawText(QRectF(x + 4, 1, 90, 22), Qt.AlignmentFlag.AlignVCenter, self._time_text(tick))
                tick += step
            painter.setPen(QPen(QColor("#b4c7d8"), 1))
            painter.drawLine(QPointF(self.x_at_time(0), self.KEY_Y), QPointF(self.x_at_time(self._total_ms), self.KEY_Y))
            selected = self.selected_segment_index
            for index, segment in enumerate(self._segments):
                rect = self.segment_rect(index)
                if rect.right() < self.GUTTER - 8 or rect.left() > width + 8:
                    continue
                if segment.duration_ms:
                    if segment.kind == "no_body":
                        color = QColor("#eee1c5") if index != selected else QColor("#dcc799")
                    elif segment.kind == "unverified_body":
                        color = QColor("#e4e9ef")
                    else:
                        color = QColor("#c5dbea") if index % 2 else QColor("#dceaf4")
                        if index in self._selected_indices: color = QColor("#9fbed5")
                    painter.fillRect(rect, color)
                    if index in self._selected_indices:
                        painter.setPen(QPen(QColor("#5a88aa"), 1.5))
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.drawRect(rect.adjusted(.7, .7, -.7, -.7))
                    if rect.width() > 37:
                        duration = self._time_text(segment.duration_ms) + ("*" if self._converted_ticks else "")
                        text = f"{self._label(index)} · {duration}" if rect.width() > 135 else duration
                        elided = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(1, int(rect.width() - 8)))
                        painter.setPen(QColor("#65573a") if segment.kind == "no_body" else QColor("#3f637f"))
                        painter.drawText(rect.adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignCenter, elided)
                x = self.x_at_time(segment.start_ms)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#426e8f") if index in self._selected_indices else QColor("#86a6be"))
                painter.drawPolygon(QPolygonF([QPointF(x, self.KEY_Y - 5), QPointF(x + 5, self.KEY_Y),
                                               QPointF(x, self.KEY_Y + 5), QPointF(x - 5, self.KEY_Y)]))
            play_x = self.x_at_time(self._absolute_ms)
            painter.setPen(QPen(QColor("#bd8731"), 1.5))
            painter.drawLine(QPointF(play_x, 22), QPointF(play_x, 99))
            painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QColor("#bd8731"))
            painter.drawPolygon(QPolygonF([QPointF(play_x - 4, 17), QPointF(play_x + 4, 17), QPointF(play_x, 23)]))
        else:
            painter.setPen(QColor("#8294a6"))
            painter.drawText(QRect(self.GUTTER, 25, width - self.GUTTER, 65), Qt.AlignmentFlag.AlignCenter, self._empty_message)
        painter.restore()
        # Selection data uses a fixed strip; bar widths remain strictly temporal.
        painter.fillRect(QRect(0, 101, width, max(0, height - 101)), QColor("#f7f9fc"))
        painter.setPen(QColor("#dce5ee")); painter.drawLine(0, 101, width, 101)
        first, second = self.segment_info()
        painter.setPen(QColor("#506e86"))
        painter.drawText(QRect(self.GUTTER + 10, 104, width - self.GUTTER - 18, 21), Qt.AlignmentFlag.AlignVCenter, first)
        painter.setPen(QColor("#7c8d9d"))
        painter.drawText(QRect(self.GUTTER + 10, 126, width - self.GUTTER - 18, 20), Qt.AlignmentFlag.AlignVCenter, second)
        painter.fillRect(QRect(0, 0, self.GUTTER, height), QColor("#f0f4f8"))
        painter.setPen(QColor("#d6e1eb")); painter.drawLine(self.GUTTER - 1, 0, self.GUTTER - 1, height)
        painter.setPen(QColor("#6f8397"))
        ruler_label = "本機動作 · s / ms" if self._editable else ("預覽換算 · s / ms*" if self._converted_ticks else ("預覽時間 · s / ms" if self._preview_only else "來源時間 · s / ms"))
        painter.drawText(QRect(12, 0, self.GUTTER - 20, 28), Qt.AlignmentFlag.AlignVCenter, ruler_label)
        track = "我的動作段" if self._editable else ("姿勢段（錄製觀測）" if self._recorded else ("圖片預覽段" if self._image_sheet else "來源幀與持續時間"))
        painter.drawText(QRect(12, 32, self.GUTTER - 20, 29), Qt.AlignmentFlag.AlignVCenter, track)
        painter.setPen(QColor("#91a1b1"))
        count = f"{len(self._segments)} 本機段" if self._editable else f"{len(self._segments)} 段 · {len(self._frames)} 原樣本"
        painter.drawText(QRect(12, 65, self.GUTTER - 20, 28), Qt.AlignmentFlag.AlignVCenter, count)
        painter.drawText(QRect(12, 105, self.GUTTER - 20, 20), Qt.AlignmentFlag.AlignVCenter, "選中段時間")
        painter.drawText(QRect(12, 127, self.GUTTER - 20, 20), Qt.AlignmentFlag.AlignVCenter, "本機段選取" if self._editable else "來源樣本範圍")
        self._paint_tracks(painter, width, height)

    def _paint_tracks(self, painter: QPainter, width: int, height: int) -> None:
        painter.save()
        painter.setClipRect(0, self.TRACKS_TOP, width, max(0, height - self.TRACKS_TOP))
        painter.fillRect(QRect(0, self.TRACKS_TOP, width, max(0, height - self.TRACKS_TOP)), QColor("#f9fbfd"))
        for index, (row_type, key) in enumerate(self.track_rows):
            y = self.TRACKS_TOP + index * self.TRACK_HEIGHT - self.verticalScrollBar().value()
            if y + self.TRACK_HEIGHT < self.TRACKS_TOP or y >= height:
                continue
            if row_type == "group":
                keys = self._track_groups[key]
                visible = any(track not in self._hidden_tracks for track in keys)
                painter.fillRect(QRect(0, y, width, self.TRACK_HEIGHT), QColor("#e9f0f6"))
                painter.setPen(QColor("#57758e"))
                painter.setBrush(QColor("#57758e"))
                painter.setPen(Qt.PenStyle.NoPen)
                points = ((9, y + 7), (16, y + 12), (9, y + 17)) if key in self._collapsed_groups else ((7, y + 9), (17, y + 9), (12, y + 16))
                painter.drawPolygon(QPolygonF([QPointF(x, row_y) for x, row_y in points]))
                self._paint_visibility(painter, 29, y + 7, visible)
                painter.setPen(QColor("#57758e"))
                label = self.GROUP_LABELS[key] + f" ({len(keys)})"
                painter.drawText(QRect(48, y, self.GUTTER - 52, self.TRACK_HEIGHT), Qt.AlignmentFlag.AlignVCenter, label)
                continue
            track = self._layer_tracks[key]
            visible = key not in self._hidden_tracks and self._global_kind_visible.get(track["kind"], True)
            painter.fillRect(QRect(0, y, self.GUTTER, self.TRACK_HEIGHT), QColor("#f0f4f8"))
            painter.setPen(QColor("#60829c" if visible else "#a6b2bd"))
            self._paint_visibility(painter, 28, y + 7, visible)
            painter.setPen(QColor("#60829c" if visible else "#a6b2bd"))
            text = painter.fontMetrics().elidedText(track["label"], Qt.TextElideMode.ElideMiddle, self.GUTTER - 49)
            painter.drawText(QRect(46, y, self.GUTTER - 49, self.TRACK_HEIGHT), Qt.AlignmentFlag.AlignVCenter, text)
            painter.save()
            painter.setClipRect(self.GUTTER, y, max(0, width - self.GUTTER), self.TRACK_HEIGHT)
            color = QColor("#87b3ca" if track["kind"] in ("body", "clothes") else "#b4a1cf") if visible else QColor("#dce3e9")
            painter.setPen(QPen(QColor("#7496ad" if visible else "#bdc8d1"), 1))
            painter.setBrush(color)
            for sample, sources in track["samples"]:
                x = self.x_at_time(self._starts_ms[sample])
                duration = self._durations[sample]
                rect = QRectF(x, y + 5, duration * self._pixels_per_ms, self.TRACK_HEIGHT - 10)
                if duration:
                    painter.drawRect(rect)
                else:
                    painter.drawLine(QPointF(x, y + 4), QPointF(x, y + self.TRACK_HEIGHT - 4))
            play_x = self.x_at_time(self._absolute_ms)
            painter.setPen(QPen(QColor("#bd8731"), 1.2))
            painter.drawLine(QPointF(play_x, y), QPointF(play_x, y + self.TRACK_HEIGHT))
            painter.restore()
        painter.restore()

    @staticmethod
    def _paint_visibility(painter: QPainter, x: int, y: int, visible: bool) -> None:
        painter.setPen(QPen(QColor("#7295af"), 1))
        painter.setBrush(QColor("#7295af" if visible else "#ffffff"))
        painter.drawRect(QRectF(x, y, 11, 11))
        if visible:
            painter.setPen(QPen(QColor("#ffffff"), 1.4))
            painter.drawLine(QPointF(x + 2, y + 5), QPointF(x + 4.5, y + 8))
            painter.drawLine(QPointF(x + 4.5, y + 8), QPointF(x + 9, y + 2.5))
