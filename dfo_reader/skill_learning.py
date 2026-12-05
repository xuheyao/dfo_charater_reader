"""Read-only skill-learning panel; icons, levels and links require source evidence."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QStyle, QStyleOptionToolButton, QStylePainter, QToolButton, QVBoxLayout, QWidget

from .preview import _image_to_pixmap, value


class _SkillCanvas(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.edges: list[tuple[QWidget, QWidget]] = []

    def paintEvent(self, event: Any) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(QPen(QColor("#9aafbf"), 2))
        for source, target in self.edges:
            painter.drawLine(source.geometry().center(), target.geometry().center())


class _SkillTile(QToolButton):
    """Compact source icon or an explicit name mark, with a visible short name."""

    def paintEvent(self, event: Any) -> None:
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        option.text = ""
        option.icon = QIcon()
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ToolButton, option)
        if self.icon().isNull():
            font = painter.font()
            font.setPointSize(12)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor("#526a7e"))
            painter.drawText(QRect(3, 4, self.width() - 6, 30), Qt.AlignmentFlag.AlignCenter,
                             str(self.property("nameMark") or "—"))
        else:
            painter.drawPixmap(QRect((self.width() - 32) // 2, 3, 32, 32), self.icon().pixmap(QSize(32, 32)))
        font = painter.font()
        font.setPointSizeF(7.5)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor("#3d576c"))
        label = painter.fontMetrics().elidedText(self.accessibleName(), Qt.TextElideMode.ElideRight, self.width() - 6)
        painter.drawText(QRect(3, 36, self.width() - 6, 14), Qt.AlignmentFlag.AlignCenter, label)


class SkillLearningPanel(QWidget):
    actionSelected = Signal(str)
    closeRequested = Signal()
    localIconsRequested = Signal()
    TILE_WIDTH = 48
    TILE_HEIGHT = 53
    ICON_SIZE = 32
    LEVEL_BUCKETS = ((1, 20), (21, 40), (41, 60), (61, 80), (81, 100))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("skillLearningPanel")
        self.setWindowTitle("技能")
        self.setMinimumWidth(350)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.identity = QLabel("選擇角色與職業")
        self.identity.setObjectName("clipTitle")
        self.identity.setWordWrap(True)
        layout.addWidget(self.identity)
        self.status = QLabel("技能來源尚未載入")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.filter_note = QLabel("")
        self.filter_note.setObjectName("muted")
        self.filter_note.setWordWrap(True)
        layout.addWidget(self.filter_note)
        self.legend = QLabel("主動：黃　被動：綠　未明：灰　選取：藍框")
        self.legend.setObjectName("muted")
        self.legend.setWordWrap(True)
        layout.addWidget(self.legend)
        self.selection_note = QLabel("移到圖示查看完整名稱與來源")
        self.selection_note.setObjectName("muted")
        self.selection_note.setWordWrap(True)
        layout.addWidget(self.selection_note)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = _SkillCanvas()
        self.grid = QGridLayout(self.content)
        self.grid.setSpacing(8)
        self.grid.setContentsMargins(4, 4, 4, 4)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.content)
        layout.addWidget(self.scroll, 1)
        footer = QHBoxLayout()
        self.source_note = QLabel("")
        self.source_note.setObjectName("muted")
        self.source_note.setWordWrap(True)
        footer.addWidget(self.source_note, 1)
        self.local_icons_button = QPushButton("本機圖示索引")
        self.local_icons_button.setToolTip("檢視本機原始圖示表與 IMG 索引；尚未對應技能的圖片不會自動指定給技能。")
        self.local_icons_button.clicked.connect(self.localIconsRequested.emit)
        footer.addWidget(self.local_icons_button)
        close = QPushButton("關閉")
        close.clicked.connect(self.closeRequested.emit)
        footer.addWidget(close)
        layout.addLayout(footer)
        self.tiles: dict[str, QToolButton] = {}
        self._model: Any = None
        self._show_metadata = False
        self._selected_action_id = ""

    def select_action(self, action_id: str) -> None:
        self._selected_action_id = action_id
        for item_id, tile in self.tiles.items():
            tile.setChecked(item_id == action_id)
        selected = self.tiles.get(action_id)
        label = selected.accessibleName() if selected is not None else ""
        availability = str(selected.property("sourceAvailability")) if selected is not None else ""
        icon_availability = str(selected.property("iconAvailability")) if selected is not None else ""
        self.selection_note.setText("已選取：" + label + "\n" + availability + "\n" + icon_availability if label else "移到圖示查看完整名稱與來源")
        self.selection_note.setToolTip(selected.toolTip() if selected is not None else "")

    def _choose_action(self, action_id: str) -> None:
        self.select_action(action_id)
        self.actionSelected.emit(action_id)

    @staticmethod
    def _skill_type(node: Any) -> tuple[str, str]:
        source_type = str(value(node, "skill_type", "")).strip().casefold()
        if "passive" in source_type or "被動" in source_type or "被动" in source_type:
            return "passive", "被動"
        if "active" in source_type or "主動" in source_type or "主动" in source_type:
            return "active", "主動"
        return "unknown", "類型未明"

    @staticmethod
    def _name_mark(label: str) -> str:
        words = label.replace("-", " ").replace("_", " ").split()
        if len(words) > 1:
            return "".join(word[0].upper() for word in words[:3])
        return label[:2].upper() or "—"

    @classmethod
    def _source_availability(cls, node: Any) -> str:
        status = str(value(node, "playback_status", ""))
        if status == "metadata_only" and cls._skill_type(node)[0] == "passive":
            return "被動技能資料 · 目前沒有獨立播放序列"
        return {"playable_recording": "本機來源：錄製可預覽", "playable_animation": "本機來源：動畫可預覽",
                "image_candidate": "本機來源：僅貼圖索引，原生順序未解析", "recording_pending": "本機來源：錄製待核對",
                "recording_unsupported": "本機來源：錄製格式尚未支援", "metadata_only": "本機來源：僅技能資料，尚無可播放序列"}.get(
                    status, "本機動作來源尚未核對")

    def _tile_label(self, label: str) -> str:
        metrics = self.fontMetrics()
        lines: list[str] = []
        line = ""
        for word in label.split(" "):
            candidate = (line + " " + word).strip()
            if line and metrics.horizontalAdvance(candidate) > 80:
                lines.append(line)
                line = ""
            for character in word:
                if line and metrics.horizontalAdvance(line + character) > 80:
                    lines.append(line)
                    line = ""
                line += character
            if metrics.horizontalAdvance(candidate) <= 80:
                line = candidate
        if line:
            lines.append(line)
        if len(lines) > 3:
            lines = [*lines[:2], metrics.elidedText(" ".join(lines[2:]), Qt.TextElideMode.ElideRight, 80)]
        return "\n".join(lines)

    def set_identity(self, character: str, job: str) -> None:
        self.identity.setText("  ›  ".join(part for part in (character, job) if part))

    def set_busy(self) -> None:
        self.status.setText("正在讀取本機圖示與既有參考快取…")

    def set_error(self, message: str) -> None:
        self.status.setText(message)

    @staticmethod
    def _icon_pixmap(source: Any) -> tuple[Any, str]:
        """Decode the supplied reference; one bad icon must not hide the panel."""
        try:
            if isinstance(source, QIcon):
                pixmap = source.pixmap(QSize(32, 32))
            elif isinstance(source, (str, Path)):
                from PySide6.QtGui import QPixmap
                pixmap = QPixmap(str(source))
            else:
                pixmap = _image_to_pixmap(source)
            return pixmap, "ok" if not pixmap.isNull() else "decode_error" if source is not None else "missing"
        except (OSError, ValueError, RuntimeError, TypeError):
            return _image_to_pixmap(None), "decode_error"

    def set_catalog(self, model: Any, *, show_metadata: bool = False) -> None:
        self._model = model
        self._show_metadata = show_metadata
        scroll_position = self.scroll.verticalScrollBar().value()
        while self.grid.count():
            widget = self.grid.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.tiles.clear()
        self.content.edges.clear()
        nodes = tuple(value(model, "nodes", value(model, "skills", ())))
        all_nodes = nodes
        total_nodes = len(nodes)
        nodes = tuple(node for node in nodes if show_metadata or str(value(node, "playback_status", "")) != "metadata_only"
                      or self._skill_type(node)[0] == "passive")
        group_labels = {str(value(group, "id", "")): str(value(group, "label", value(group, "id", "技能")))
                        for group in value(model, "groups", ())}
        buckets: list[list[Any]] = [[] for _ in self.LEVEL_BUCKETS]
        outside = []
        for node in nodes:
            level = value(node, "required_level")
            bucket = next((index for index, (lower, upper) in enumerate(self.LEVEL_BUCKETS)
                           if isinstance(level, int) and not isinstance(level, bool) and lower <= level <= upper), None)
            (outside if bucket is None else buckets[bucket]).append(node)
        self.bucket_headers = []
        for column, (lower, upper) in enumerate(self.LEVEL_BUCKETS):
            header = QLabel(f"{lower}–{upper}")
            header.setObjectName("sectionTitle")
            header.setAlignment(Qt.AlignmentFlag.AlignCenter)
            header.setToolTip(f"來源學習等級 {lower}–{upper}")
            self.bucket_headers.append(header)
            self.grid.addWidget(header, 0, column)
            self.grid.setColumnStretch(column, 1)
        outside_row = max(map(len, buckets), default=0) + 2
        if outside:
            heading = QLabel("等級未明／超出 1–100")
            heading.setObjectName("sectionTitle")
            self.grid.addWidget(heading, outside_row, 0, 1, 5)
        for column, members in enumerate((*buckets, outside)):
            members.sort(key=lambda node: (not isinstance(value(node, "required_level"), int),
                                          value(node, "required_level") if isinstance(value(node, "required_level"), int) else 0,
                                          str(value(node, "label", "")).casefold()))
            for position, node in enumerate(members):
                action_id = str(value(node, "action_id", value(node, "id", "")))
                tile = _SkillTile()
                tile.setObjectName("learnSkill_" + action_id)
                tile.setFixedSize(self.TILE_WIDTH, self.TILE_HEIGHT)
                tile.setIconSize(QSize(self.ICON_SIZE, self.ICON_SIZE))
                tile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
                tile.setCheckable(True)
                label = str(value(node, "label", action_id))
                tile.setProperty("nameMark", self._name_mark(label))
                pixmap, icon_decode = self._icon_pixmap(value(node, "icon") or value(node, "thumbnail"))
                tile.setProperty("iconDecodeStatus", icon_decode)
                tile.setIcon(QIcon(pixmap) if not pixmap.isNull() else QIcon())
                tile.setText(self._tile_label(label) if not pixmap.isNull() else self._tile_label(label) + "\n圖示未取得")
                skill_type, type_label = self._skill_type(node)
                tile.setProperty("skillType", skill_type)
                background, border = {"active": ("#fff0be", "#d6b34b"), "passive": ("#d9f0d9", "#79ac7a"),
                                      "unknown": ("#eef1f4", "#bdc9d3")}[skill_type]
                tile.setStyleSheet(f"QToolButton {{background:{background};border:1px solid {border};border-radius:4px;padding:3px;}}"
                                  "QToolButton:hover {border:2px solid #6f9cbc;}"
                                  "QToolButton:checked {border:3px solid #286f9f;}"
                                  "QToolButton:focus {border:2px dashed #286f9f;}")
                icon_kind = str(value(node, "icon_kind", value(value(node, "icon_ref"), "source_kind", "")))
                tile.setProperty("iconKind", icon_kind)
                tile.setProperty("iconAvailability", "圖示讀取失敗 · 顯示名稱標記，詳見來源" if icon_decode == "decode_error" else
                                 "本機圖示尚無對應 · 顯示名稱標記" if pixmap.isNull() else
                                 "圖示：既有 Wiki 參考快取" if icon_kind == "wiki_reference_icon" else "圖示：本機來源")
                attribution = ("名稱標記 · 本機圖示尚未核對，並非原始技能圖示" if pixmap.isNull() else
                               "Wiki 參考圖示" if icon_kind == "wiki_reference_icon" else
                               "本機腳本明確引用的圖示" if icon_kind == "local_script_icon" else
                               "原始來源圖示" if "native_icon" in icon_kind else
                               "來源圖示")
                if icon_kind == "wiki_reference_icon" and not pixmap.isNull():
                    attribution += " · 僅使用既有快取"
                level = value(node, "required_level")
                level_label = f"Lv.{level}" if isinstance(level, int) else str(value(node, "level_text", "")) or "等級未解析"
                group = group_labels.get(str(value(node, "group_id", "")), "")
                availability = self._source_availability(node)
                tile.setProperty("sourceAvailability", availability)
                details = [label, type_label + " · " + level_label, availability, group, attribution,
                           str(value(node, "detail", "")), str(value(node, "icon_status", ""))]
                if str(value(node, "playback_status", "")) == "metadata_only":
                    details.insert(2, "資料說明 · 尚無可播放來源")
                details.extend(str(path) for path in value(node, "source_paths", ()))
                details.extend(str(note) for note in value(node, "icon_notes", ()))
                details.extend(str(path) for path in value(node, "icon_source_paths", ()))
                tile.setToolTip("\n".join(part for part in details if part))
                tile.setAccessibleName(label)
                tile.setAccessibleDescription("\n".join(part for part in details if part))
                tile.setChecked(action_id == self._selected_action_id)
                tile.clicked.connect(lambda checked=False, action_id=action_id: self._choose_action(action_id))
                self.tiles[action_id] = tile
                tile.setProperty("levelBucket", column if column < 5 else -1)
                self.grid.addWidget(tile, 1 + position if column < 5 else outside_row + 1 + position // 5,
                                    column if column < 5 else position % 5, alignment=Qt.AlignmentFlag.AlignHCenter)
        real_icons = sum(not tile.icon().isNull() for tile in self.tiles.values())
        native_icons = sum(not tile.icon().isNull() and "native_icon" in str(tile.property("iconKind")) for tile in self.tiles.values())
        script_icons = sum(not tile.icon().isNull() and tile.property("iconKind") == "local_script_icon" for tile in self.tiles.values())
        wiki_icons = sum(not tile.icon().isNull() and tile.property("iconKind") == "wiki_reference_icon" for tile in self.tiles.values())
        icon_status = f"本機圖示 {native_icons + script_icons}（原始 {native_icons}／腳本 {script_icons}） · Wiki 參考 {wiki_icons}（快取） · 名稱標記 {len(nodes) - real_icons}"
        other_icons = real_icons - native_icons - script_icons - wiki_icons
        if other_icons:
            icon_status += f" · 其他來源 {other_icons}"
        status = (f"顯示 {len(nodes)} / {total_nodes} 個來源技能 · {icon_status}" if nodes else
                  f"{total_nodes} 項資料說明已隱藏；可在資料來源開啟。" if total_nodes else "目前沒有可顯示的技能來源")
        self.status.setText(str(value(model, "status", "")) or status)
        hidden_active = sum(str(value(node, "playback_status", "")) == "metadata_only"
                            and self._skill_type(node)[0] == "active" for node in all_nodes) if not show_metadata else 0
        other_hidden = total_nodes - len(nodes) - hidden_active
        hidden_text = f"已隱藏 {hidden_active} 項僅資料主動技能" if hidden_active else ""
        if other_hidden:
            hidden_text += ("、" if hidden_text else "已隱藏 ") + f"{other_hidden} 項其他僅資料項目"
        self.filter_note.setText(hidden_text + " · 資料來源可顯示" if hidden_text else "")
        self.filter_note.setVisible(bool(hidden_text))
        self.status.setToolTip("圖示數量與動作來源分別核對；名稱標記並非原始技能圖示。各技能的動作可用狀態可在卡片提示查看。")
        notes = [str(note) for note in value(model, "notes", ())]
        if nodes:
            notes.insert(0, "依來源等級分五欄；原版 K 視窗的位置與連線尚未核實。")
        self.source_note.setText(notes[0] if notes else "")
        self.source_note.setToolTip("\n".join((*notes, str(value(model, "layout_source", "")), *map(str, value(model, "source_paths", ())))))
        self.scroll.verticalScrollBar().setValue(scroll_position)
        self.select_action(self._selected_action_id)
        self.content.update()
