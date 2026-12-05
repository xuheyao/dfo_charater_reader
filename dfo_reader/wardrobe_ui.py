"""Source-image wardrobe tiles and a paged picker; state transitions live in the domain."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QPainter, QPen, QColor
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMenu, QPushButton, QScrollArea, QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from .preview import _image_to_pixmap, value


STANDARD_SLOTS = ("hair", "cap", "face", "neck", "coat", "skin", "belt", "pants", "shoes")
SLOT_LABELS = {"hair": "頭髮", "cap": "帽子", "face": "臉部", "neck": "胸部", "coat": "上裝",
               "skin": "身體／皮膚", "belt": "腰部", "pants": "下裝", "shoes": "鞋子"}


class SlotButton(QToolButton):
    opened = Signal(str)
    visibilityRequested = Signal(str)
    defaultRequested = Signal(str)

    def __init__(self, slot_id: str, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.slot_id = slot_id
        self.setObjectName(f"wardrobeSlot_{slot_id}")
        self.setText(label)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setIconSize(QSize(42, 42))
        self.setFixedSize(89, 63)
        self._visible = True
        self._suppress_release = False
        self._right_timer = QTimer(self)
        self._right_timer.setSingleShot(True)
        self._right_timer.timeout.connect(lambda: self.visibilityRequested.emit(self.slot_id))
        self.clicked.connect(lambda: self.opened.emit(self.slot_id))

    @property
    def pending_single_click(self) -> bool:
        return self._right_timer.isActive()

    def flush_pending_click(self) -> None:
        if self._right_timer.isActive():
            self._right_timer.stop()
            self.visibilityRequested.emit(self.slot_id)

    def set_visible_state(self, visible: bool, *, default_active: bool = False) -> None:
        self._visible = bool(visible)
        border = "#729ab8" if default_active else "#cbdbe7"
        background = "#f0f6fa" if visible else "#edf0f4"
        self.setStyleSheet(f"QToolButton {{border:1px solid {border}; background:{background}; padding:2px; color:#61798e;}}"
                           "QToolButton:hover {border-color:#7ba2bf; background:#e6f0f7;}")
        self.update()

    def set_thumbnail(self, cell: Any) -> None:
        pixmap = _image_to_pixmap(value(cell, "thumbnail"))
        self.setIcon(QIcon(pixmap) if not pixmap.isNull() else QIcon())
        details = [SLOT_LABELS.get(self.slot_id, self.text()), str(value(cell, "label", "")), "左鍵選款 · 右鍵顯隱 · 右鍵雙擊預設／上次選擇"]
        if value(cell, "icon_kind", "") == "component_fallback":
            details.append("原部件縮圖（未找到可核實的專用時裝圖標）")
        details.extend(str(note) for note in value(cell, "notes", ()))
        details.extend(str(path) for path in value(cell, "source_paths", ()))
        self.setToolTip("\n".join(part for part in details if part))
        self.setAccessibleName(f"{self.text()}，{'顯示' if self._visible else '隱藏'}，左鍵選款，右鍵顯隱，右鍵雙擊切換預設")

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            if self._suppress_release:
                self._suppress_release = False
            else:
                self._right_timer.start(QApplication.doubleClickInterval() + 25)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self._right_timer.stop()
            self._suppress_release = True
            self.defaultRequested.emit(self.slot_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: Any) -> None:
        event.accept()

    def paintEvent(self, event: Any) -> None:
        super().paintEvent(event)
        if not self._visible:
            painter = QPainter(self)
            painter.setPen(QPen(QColor("#9aa9b6"), 2))
            painter.drawLine(13, 12, self.width() - 13, self.height() - 25)


class OutfitGallery(QDialog):
    """Saved outfits use a composited standing image with the name underneath."""
    presetSelected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("savedOutfitGallery")
        self.setWindowTitle("選擇已保存時裝套")
        self.resize(470, 400)
        layout = QVBoxLayout(self)
        self.status = QLabel("尚未保存時裝套")
        self.status.setObjectName("muted")
        layout.addWidget(self.status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.content = QWidget()
        self.grid = QGridLayout(self.content)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        scroll.setWidget(self.content)
        layout.addWidget(scroll)
        self.tiles: dict[str, QToolButton] = {}

    def set_presets(self, presets: Any, thumbnails: dict[str, Any]) -> None:
        while self.grid.count():
            entry = self.grid.takeAt(0)
            entry.widget().hide()
            entry.widget().deleteLater()
        self.tiles.clear()
        for position, preset in enumerate(presets):
            preset_id = str(value(preset, "id", ""))
            tile = QToolButton()
            tile.setObjectName(f"savedOutfit_{preset_id}")
            tile.setFixedSize(130, 144)
            tile.setIconSize(QSize(80, 96))
            tile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            label = str(value(preset, "label", "時裝套"))
            tile.setProperty("preset_label", label)
            # A full timestamp remains readable beneath the standing image.
            tile.setText(label.replace(" ", "\n", 1) if len(label) >= 19 and label[:4].isdigit()
                         and label[4:5] == "-" else label)
            tile.clicked.connect(lambda checked=False, preset_id=preset_id: self._choose(preset_id))
            self.tiles[preset_id] = tile
            self.grid.addWidget(tile, position // 3, position % 3)
            self.set_thumbnail(preset_id, thumbnails.get(preset_id))
        self.status.setText(f"{len(self.tiles)} 套已保存搭配" if self.tiles else "尚未保存時裝套")

    def set_thumbnail(self, preset_id: str, cell: Any) -> None:
        tile = self.tiles.get(preset_id)
        if tile is None:
            return
        pixmap = (_image_to_pixmap(value(cell, "thumbnail"))
                  if value(cell, "icon_kind") == "outfit_standing" else _image_to_pixmap(None))
        tile.setIcon(QIcon(pixmap) if not pixmap.isNull() else QIcon())
        notes = [str(tile.property("preset_label") or tile.text()),
                 "完整搭配的站姿預覽" if not pixmap.isNull() else "站姿預覽待讀取或此角色尚無已核實站姿"]
        notes.extend(str(note) for note in value(cell, "notes", ()))
        tile.setToolTip("\n".join(notes))

    def _choose(self, preset_id: str) -> None:
        self.presetSelected.emit(preset_id)
        self.accept()


class WardrobePicker(QWidget):
    pageRequested = Signal(str, int)
    itemChosen = Signal(str, object)
    cancelled = Signal()
    PAGE_SIZE = 32
    COLUMNS = 8

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("wardrobePicker")
        self._slot_id = ""
        self._page = 0
        self._total_pages = 0
        self._selected_id: str | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.tabs = QTabBar()
        self.tabs.setObjectName("wardrobeCategoryTabs")
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.currentChanged.connect(self._tab_changed)
        layout.addWidget(self.tabs)
        self.status_label = QLabel("選擇款式")
        self.status_label.setObjectName("muted")
        status_row = QHBoxLayout()
        status_row.addWidget(self.status_label, 1)
        self.cancel_button = QPushButton("取消讀取")
        self.cancel_button.setFixedHeight(27)
        self.cancel_button.clicked.connect(self.cancelled)
        status_row.addWidget(self.cancel_button)
        layout.addLayout(status_row)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(4)
        self.product_grid = grid
        self.tiles: list[QToolButton] = []
        for position in range(self.PAGE_SIZE):
            tile = QToolButton()
            tile.setObjectName(f"wardrobeProduct_{position}")
            tile.setFixedSize(46, 44)
            tile.setIconSize(QSize(38, 38))
            tile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            tile.clicked.connect(lambda checked=False, tile=tile: self._choose(tile))
            tile.setEnabled(False)
            self.tiles.append(tile)
            grid.addWidget(tile, position // self.COLUMNS, position % self.COLUMNS)
        layout.addLayout(grid)
        paging = QHBoxLayout()
        self.previous_button = QPushButton("上一頁")
        self.previous_button.clicked.connect(lambda: self.request_page(self._page - 1))
        self.next_button = QPushButton("下一頁")
        self.next_button.clicked.connect(lambda: self.request_page(self._page + 1))
        self.page_label = QLabel("—")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        paging.addWidget(self.previous_button)
        paging.addWidget(self.page_label, 1)
        paging.addWidget(self.next_button)
        layout.addLayout(paging)
        self.setToolTip("每列兩組配色；依來源分組，缺色保留空位。")
        self.set_busy()

    @property
    def slot_id(self) -> str:
        return self._slot_id

    @property
    def page(self) -> int:
        return self._page

    def set_slots(self, slots: Any) -> None:
        previous = self._slot_id
        with QSignalBlocker(self.tabs):
            while self.tabs.count():
                self.tabs.removeTab(0)
            for slot in slots:
                index = self.tabs.addTab(str(value(slot, "label", value(slot, "id", ""))))
                self.tabs.setTabData(index, str(value(slot, "id", "")))
            target = next((i for i in range(self.tabs.count()) if self.tabs.tabData(i) == previous), 0)
            self.tabs.setCurrentIndex(target)

    def open_slot(self, slot_id: str, selected_id: str | None) -> None:
        self._slot_id = slot_id
        self._selected_id = selected_id
        with QSignalBlocker(self.tabs):
            for index in range(self.tabs.count()):
                if self.tabs.tabData(index) == slot_id:
                    self.tabs.setCurrentIndex(index)
                    break
        self.set_busy()
        self.show()

    def _tab_changed(self, index: int) -> None:
        if index >= 0:
            self._slot_id = str(self.tabs.tabData(index))
            self.set_busy()
            self.pageRequested.emit(self._slot_id, -1)

    def request_page(self, page: int) -> None:
        if 0 <= page < self._total_pages:
            self.set_busy()
            self.pageRequested.emit(self._slot_id, page)

    def set_busy(self) -> None:
        self._total_pages = 0
        self.page_label.setText("—")
        self.status_label.setText("讀取時裝圖片…")
        self.cancel_button.show()
        for tile in self.tiles:
            tile.setEnabled(False)
            tile.setIcon(QIcon())
            tile.setText("")
            tile.setProperty("item_id", None)
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)

    def set_error(self, message: str) -> None:
        self.cancel_button.hide()
        self.status_label.setText("此頁暫時無法讀取")
        self.status_label.setToolTip(message)

    def set_selected(self, item_id: str | None) -> None:
        self._selected_id = item_id
        for tile in self.tiles:
            self._style_tile(tile)

    def set_page(self, page: Any, selected_id: str | None) -> None:
        self.cancel_button.hide()
        self._page = int(value(page, "page", 0))
        self._total_pages = int(value(page, "total_pages", 0))
        self._selected_id = selected_id
        cells = tuple(value(page, "items", ()))
        for position, tile in enumerate(self.tiles):
            cell = cells[position] if position < len(cells) else None
            item_id = value(cell, "item_id")
            tile.setProperty("item_id", item_id)
            tile.setProperty("group_id", value(cell, "group_id", ""))
            tile.setProperty("color_id", value(cell, "color_id"))
            tile.setEnabled(item_id is not None)
            tile.setText("")
            pixmap = _image_to_pixmap(value(cell, "thumbnail"))
            tile.setIcon(QIcon(pixmap) if not pixmap.isNull() else QIcon())
            tooltip = [str(value(cell, "label", "")), str(value(cell, "status", ""))]
            if item_id is None:
                tooltip.append("此配色未找到來源；沒有以其他款式填補。")
            elif value(cell, "icon_kind", "") == "component_fallback":
                tooltip.append("原部件縮圖（未找到可核實的專用時裝圖標）")
            tooltip.extend(str(note) for note in value(cell, "notes", ()))
            tooltip.extend(str(path) for path in value(cell, "source_paths", ()))
            tile.setToolTip("\n".join(part for part in tooltip if part))
            tile.setAccessibleName(str(value(cell, "label", "沒有此配色來源")))
            self._style_tile(tile)
        self.status_label.setText(f"{int(value(page, 'total_items', 0))} 款 · 移上圖片查看來源")
        self.status_label.setToolTip("\n".join(str(note) for note in value(page, "notes", ())))
        self.page_label.setText(f"{self._page + 1} / {max(1, self._total_pages)}")
        self.previous_button.setEnabled(self._page > 0)
        self.next_button.setEnabled(self._page + 1 < self._total_pages)

    def _style_tile(self, tile: QToolButton) -> None:
        selected = tile.property("item_id") is not None and tile.property("item_id") == self._selected_id
        tile.setStyleSheet("QToolButton {border:2px solid #6494b6; background:#e1eef7; padding:4px;}" if selected else
                           "QToolButton {border:1px solid #d2e0eb; background:#fbfcfe; padding:5px;} QToolButton:hover {border-color:#82a8c4;}")

    def _choose(self, tile: QToolButton) -> None:
        item_id = tile.property("item_id")
        if item_id is not None:
            self.set_selected(str(item_id))
            self.itemChosen.emit(self._slot_id, item_id)


class GridWardrobePanel(QFrame):
    outfitChanged = Signal(object)
    presetSelected = Signal(str)
    saveRequested = Signal(str)
    slotOpened = Signal(str)
    visibilityRequested = Signal(str)
    defaultRequested = Signal(str)
    noneRequested = Signal()
    restoreRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("wardrobePanel")
        self.setFixedWidth(422)
        self._wardrobe: Any = None
        self._outfit: dict[str, dict[str, Any]] = {}
        self._states: dict[str, Any] = {}
        self._thumbnails: dict[str, Any] = {}
        self.missing_items: dict[str, Any] = {}
        self._presets: tuple[Any, ...] = ()
        self._preset_thumbnails: dict[str, Any] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 5, 9, 5)
        layout.setSpacing(5)
        heading = QHBoxLayout()
        title = QLabel("時裝")
        title.setObjectName("sectionTitle")
        heading.addWidget(title, 1)
        heading.addWidget(QLabel("選款 · 每頁 32 張"))
        layout.addLayout(heading)
        self.picker = WardrobePicker()
        layout.addWidget(self.picker)
        lower = QHBoxLayout()
        lower.setSpacing(8)
        controls = QVBoxLayout()
        controls.setSpacing(5)
        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.none_button = QPushButton("全部脫下")
        self.none_button.setObjectName("outfitNoneButton")
        self.none_button.setFixedHeight(27)
        self.none_button.clicked.connect(self.disable_all)
        buttons.addWidget(self.none_button)
        self.default_button = QPushButton("預設")
        self.default_button.setFixedHeight(27)
        self.default_button.clicked.connect(self.restore_default)
        buttons.addWidget(self.default_button)
        self.extra_button = QToolButton()
        self.extra_button.setText("其他")
        self.extra_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.extra_menu = QMenu(self.extra_button)
        self.extra_button.setMenu(self.extra_menu)
        self.extra_button.hide()
        buttons.addWidget(self.extra_button)
        controls.addLayout(buttons)
        self.summary = QLabel("左鍵選款\n右鍵顯隱／雙擊還原")
        self._context_hint = ""
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        self.summary.setMaximumHeight(66)
        controls.addWidget(self.summary)
        self.save_status = QLabel("自動保存目前狀態")
        self.save_status.setObjectName("muted")
        self.save_status.setWordWrap(True)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        self.slot_buttons: dict[str, SlotButton] = {}
        for index, slot_id in enumerate(STANDARD_SLOTS):
            button = SlotButton(slot_id, "皮膚" if slot_id == "skin" else SLOT_LABELS[slot_id])
            button.setFixedSize(64, 61)
            button.setIconSize(QSize(35, 35))
            button.opened.connect(self.slotOpened)
            button.visibilityRequested.connect(self.visibilityRequested)
            button.defaultRequested.connect(self.defaultRequested)
            self.slot_buttons[slot_id] = button
            if slot_id == "skin":
                button.setToolTip("身體／皮膚 · 左鍵選款 · 右鍵顯隱／雙擊還原")
            grid.addWidget(button, index // 3, index % 3)
        lower.addLayout(grid)
        self.preset_combo = QComboBox()
        self.preset_combo.setObjectName("outfitPresetCombo")
        self.preset_combo.addItem("選擇已儲存搭配…", "")
        self.preset_combo.currentIndexChanged.connect(self._preset_changed)
        self.preset_combo.hide()
        self.preset_button = QPushButton("選擇已保存時裝套…")
        self.preset_button.setObjectName("outfitPresetGalleryButton")
        self.preset_button.clicked.connect(self.show_presets)
        controls.addWidget(self.preset_button)
        self.preset_gallery = OutfitGallery(self)
        self.preset_gallery.presetSelected.connect(self._gallery_selected)
        save_row = QHBoxLayout()
        save_row.setSpacing(5)
        self.preset_name = QLineEdit()
        self.preset_name.setObjectName("outfitPresetName")
        self.preset_name.setText(self.timestamp_name())
        self.preset_name.setPlaceholderText("時間或自訂名稱")
        self.save_button = QPushButton("另存搭配")
        self.save_button.setObjectName("saveOutfitButton")
        self.save_button.clicked.connect(self._save)
        controls.addWidget(self.preset_name)
        controls.addWidget(self.save_button)
        controls.addWidget(self.save_status)
        self.mod_button = QPushButton("Mod 匯入 · 待實作")
        self.mod_button.setObjectName("importOutfitModButton")
        self.mod_button.setEnabled(False)
        self.mod_button.setFixedHeight(27)
        self.mod_button.setToolTip("此版本尚未實作時裝 Mod 匯入。")
        controls.addWidget(self.mod_button)
        self.mod_button.hide()
        controls.addStretch()
        lower.addLayout(controls, 1)
        layout.addLayout(lower)
        self.setFixedHeight(self.sizeHint().height())

    @staticmethod
    def timestamp_name() -> str:
        return datetime.now().strftime("%Y-%m-%d %H-%M-%S")

    def reset_preset_name(self) -> None:
        self.preset_name.setText(self.timestamp_name())

    def show_presets(self) -> None:
        self.preset_gallery.show()
        self.preset_gallery.raise_()

    def _gallery_selected(self, preset_id: str) -> None:
        index = self.preset_combo.findData(preset_id)
        if index == self.preset_combo.currentIndex():
            self.presetSelected.emit(preset_id)
        elif index >= 0:
            self.preset_combo.setCurrentIndex(index)

    def set_wardrobe(self, wardrobe: Any, outfit: dict[str, Any] | None = None) -> None:
        self._wardrobe = wardrobe
        slots = {str(value(slot, "id", "")): slot for slot in value(wardrobe, "slots", ())}
        self.extra_menu.clear()
        self._thumbnails.clear()
        for slot_id, button in self.slot_buttons.items():
            button._right_timer.stop()
            button.setEnabled(slot_id in slots)
            button.setIcon(QIcon())
        extras = [slot for slot_id, slot in slots.items() if slot_id not in STANDARD_SLOTS]
        for slot in extras:
            slot_id = str(value(slot, "id"))
            action = self.extra_menu.addAction(str(value(slot, "label", slot_id)))
            action.triggered.connect(lambda checked=False, slot_id=slot_id: self.slotOpened.emit(slot_id))
        self.extra_menu.addAction("導入時裝 Mod · 尚未實作").setEnabled(False)
        self.extra_button.setVisible(bool(extras))
        self.summary.setToolTip("\n".join(str(note) for note in value(wardrobe, "notes", ())))
        self.set_outfit(outfit if outfit is not None else dict(value(wardrobe, "default_outfit", {})))
        for control in (self.none_button, self.default_button, self.save_button, self.preset_name):
            control.setEnabled(bool(slots))

    @property
    def outfit(self) -> dict[str, dict[str, Any]]:
        return {slot: dict(choice) for slot, choice in self._outfit.items()}

    def set_outfit(self, outfit: dict[str, Any]) -> None:
        self._outfit = {slot: {"enabled": bool(value(choice, "enabled", False)), "item_id": value(choice, "item_id")}
                        for slot, choice in outfit.items()}
        self._update_tiles()

    def set_state(self, state: Any, missing_sources: Any = ()) -> None:
        self._states = dict(value(state, "slots", {}))
        self.missing_items = {str(index): message for index, message in enumerate(missing_sources)}
        self.set_outfit(self._states)

    def _update_tiles(self) -> None:
        for slot_id, button in self.slot_buttons.items():
            choice = self._outfit.get(slot_id, {})
            button.set_visible_state(bool(choice.get("enabled", False)),
                                      default_active=bool(value(self._states.get(slot_id), "default_active", False)))
            if slot_id in self._thumbnails:
                button.set_thumbnail(self._thumbnails[slot_id])
        self._update_summary()

    def set_thumbnails(self, thumbnails: dict[str, Any]) -> None:
        self._thumbnails = dict(thumbnails)
        for slot_id, button in self.slot_buttons.items():
            button.set_thumbnail(thumbnails.get(slot_id))

    def _update_summary(self) -> None:
        text = "左鍵選款 · 右鍵顯隱／雙擊還原" if value(self._wardrobe, "slots", ()) else "選擇角色後載入時裝"
        if self.missing_items:
            text = "部分來源缺少，保留已存搭配；此處僅供預覽。"
        if self._context_hint:
            text = self._context_hint
        self.summary.setText(text)

    def set_context_hint(self, text: str) -> None:
        self._context_hint = text
        self._update_summary()

    def set_presets(self, presets: Any, selected: str = "") -> None:
        self._presets = tuple(presets)
        valid_ids = {str(value(preset, "id", "")) for preset in self._presets}
        self._preset_thumbnails = {key: cell for key, cell in self._preset_thumbnails.items() if key in valid_ids}
        with QSignalBlocker(self.preset_combo):
            self.preset_combo.clear()
            self.preset_combo.addItem("選擇已儲存搭配…", "")
            for preset in self._presets:
                self.preset_combo.addItem(str(value(preset, "label", "搭配")), value(preset, "id", ""))
            self.preset_combo.setCurrentIndex(max(0, self.preset_combo.findData(selected)))
        self.preset_gallery.set_presets(self._presets, self._preset_thumbnails)

    def set_preset_thumbnail(self, preset_id: str, cell: Any) -> None:
        self._preset_thumbnails[preset_id] = cell
        self.preset_gallery.set_thumbnail(preset_id, cell)

    def flush_pending_clicks(self) -> None:
        for button in self.slot_buttons.values():
            button.flush_pending_click()

    def disable_all(self) -> None:
        self.flush_pending_clicks()
        self.noneRequested.emit()

    def restore_default(self) -> None:
        self.flush_pending_clicks()
        self.restoreRequested.emit()

    def _save(self) -> None:
        self.flush_pending_clicks()
        self.saveRequested.emit(self.preset_name.text().strip())

    def _preset_changed(self, index: int) -> None:
        preset_id = self.preset_combo.itemData(index)
        if preset_id:
            self.presetSelected.emit(str(preset_id))
