"""A small paged index of original poses; pages never imply animation order."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRect, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSpinBox, QStyle, QStyleOptionToolButton, QToolButton, QVBoxLayout, QWidget

from .preview import _image_to_pixmap, value


class _PoseTile(QToolButton):
    """The index floats over the image instead of reserving a caption row."""
    def __init__(self):
        super().__init__()
        self.setMinimumSize(44, 34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self):
        return QSize(57, 49)

    def minimumSizeHint(self):
        return QSize(44, 34)

    def paintEvent(self, event):
        painter = QPainter(self)
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        option.text, option.icon = "", QIcon()
        self.style().drawComplexControl(QStyle.ComplexControl.CC_ToolButton, option, painter, self)
        if not self.icon().isNull():
            sizes = self.icon().availableSizes()
            pixmap = self.icon().pixmap(sizes[-1] if sizes else QSize(128, 128))
            target = self.rect().adjusted(2, 2, -2, -2)
            scaled = pixmap.size().scaled(target.size(), Qt.AspectRatioMode.KeepAspectRatio)
            image_rect = QRect(target.center().x() - scaled.width() // 2,
                               target.center().y() - scaled.height() // 2, scaled.width(), scaled.height())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawPixmap(image_rect, pixmap)
        if self.text():
            font = QFont(self.font())
            font.setPixelSize(9)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(self.text()) + 4
            badge = QRect(2, 2, width, 12)
            painter.fillRect(badge, QColor(248, 251, 254, 205))
            painter.setPen(QColor("#3d576c"))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self.text())


class PoseBrowser(QWidget):
    pageRequested = Signal(str, int)
    poseSelected = Signal(str, int)
    autoBrowseChanged = Signal(bool)
    previewOptionsChanged = Signal()
    savedOutfitsRequested = Signal()
    tableChanged = Signal(str)
    selectionChanged = Signal(str, object)
    COLUMNS = 4
    ROWS = 8
    PAGE_SIZE = COLUMNS * ROWS

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("originalPoseBrowser")
        self._page = 0
        self._total_pages = 0
        self._total_items = 0
        self._selected_index = -1
        self._selected_indices: set[int] = set()
        self._selection_anchor = -1
        self._table_id = ""
        self._expanded_dialog: QDialog | None = None
        self._original_parent: QWidget | None = None
        self._original_layout: Any = None
        self._original_index = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        title = QLabel("全部原始姿勢")
        title.setToolTip("先預讀當頁 32 張姿勢縮圖，再於背景準備目前表的其他縮圖；完整畫面與圖層在選取時讀取。")
        title.setObjectName("sectionTitle")
        heading = QHBoxLayout()
        heading.addWidget(title, 1)
        self.expand_button = QPushButton("放大")
        self.expand_button.setFixedSize(46, 25)
        self.expand_button.clicked.connect(self.toggle_expanded)
        heading.addWidget(self.expand_button)
        layout.addLayout(heading)
        self.table_combo = QComboBox()
        self.table_combo.setObjectName("poseGalleryTable")
        self.table_combo.setMinimumContentsLength(8)
        self.table_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.table_combo.currentIndexChanged.connect(self._table_changed)
        self.table_combo.hide()
        grid = self.thumbnail_grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(3)
        self.tiles: list[QToolButton] = []
        for index in range(self.PAGE_SIZE):
            tile = _PoseTile()
            tile.setObjectName(f"poseThumbnail_{index}")
            tile.clicked.connect(lambda checked=False, tile=tile: self._choose(tile, QApplication.keyboardModifiers()))
            tile.setEnabled(False)
            self.tiles.append(tile)
            grid.addWidget(tile, index // self.COLUMNS, index % self.COLUMNS)
        for column in range(self.COLUMNS):
            grid.setColumnStretch(column, 1)
        for row in range(self.ROWS):
            grid.setRowStretch(row, 1)
        layout.addLayout(grid, 1)
        paging = QHBoxLayout()
        paging.setSpacing(4)
        self.previous_button = QPushButton("‹")
        self.previous_button.setFixedSize(26, 26)
        self.previous_button.clicked.connect(lambda: self.request_page(self._page - 1))
        self.next_button = QPushButton("›")
        self.next_button.setFixedSize(26, 26)
        self.next_button.clicked.connect(lambda: self.request_page(self._page + 1))
        self.page_label = QLabel("尚未載入")
        self.page_label.setObjectName("muted")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        paging.addWidget(self.previous_button)
        paging.addWidget(self.page_label, 1)
        paging.addWidget(self.next_button)
        self.index_jump = QSpinBox()
        self.index_jump.setObjectName("poseGalleryIndexJump")
        self.index_jump.setRange(0, 0)
        self.index_jump.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.index_jump.setKeyboardTracking(False)
        self.index_jump.setFixedWidth(49)
        self.index_jump.setFixedHeight(26)
        self.index_jump.setToolTip("輸入整數索引後按 Enter 跳轉")
        self.index_jump.lineEdit().returnPressed.connect(self.jump_to_index)
        paging.addWidget(QLabel("索引"))
        paging.addWidget(self.index_jump)
        layout.addLayout(paging)
        browse_row = QHBoxLayout()
        browse_row.setSpacing(4)
        self.autoplay_button = QPushButton("姿勢自動巡覽")
        self.autoplay_button.setObjectName("poseAutoplayButton")
        self.autoplay_button.setCheckable(True)
        self.autoplay_button.setFixedHeight(26)
        self.autoplay_button.setToolTip("按來源索引逐張預覽；巡覽節奏不是來源動畫時長。")
        self.autoplay_button.toggled.connect(self._autoplay_toggled)
        browse_row.addWidget(self.autoplay_button, 1)
        self.saved_outfits_button = self.template_button = QPushButton("專屬服裝")
        self.template_button.setObjectName("poseOutfitTemplateButton")
        self.template_button.setFixedHeight(26)
        self.template_button.clicked.connect(self.savedOutfitsRequested)
        browse_row.addWidget(self.template_button)
        layout.addLayout(browse_row)
        outfit_row = QHBoxLayout()
        outfit_row.setSpacing(7)
        self.apply_outfit_check = QCheckBox("套用時裝")
        self.apply_outfit_check.setObjectName("poseApplyOutfit")
        self.apply_outfit_check.setChecked(True)
        self.apply_outfit_check.setToolTip("原始姿勢的縮圖與主畫面使用同一份專屬服裝；關閉後只顯示身體，不影響右側衣櫃。")
        self.apply_outfit_check.toggled.connect(self.previewOptionsChanged)
        outfit_row.addWidget(self.apply_outfit_check)
        self.keep_hair_check = QCheckBox("保留頭髮")
        self.keep_hair_check.setObjectName("poseKeepHair")
        self.keep_hair_check.setToolTip("未套用時裝時，保留專屬服裝或基礎搭配中的頭髮；不使用即時衣櫃。")
        self.keep_hair_check.toggled.connect(self.previewOptionsChanged)
        outfit_row.addWidget(self.keep_hair_check)
        outfit_row.addStretch()
        layout.addLayout(outfit_row)
        self.set_template_caption("")

    def set_template_caption(self, label: str) -> None:
        label = label or "可用基礎搭配（未核實官方轉職預設）"
        self.template_button.setToolTip(f"目前：{label}\n僅影響原始姿勢的縮圖與主畫面；右側衣櫃獨立。")

    @property
    def table_id(self) -> str:
        return self._table_id

    @property
    def page(self) -> int:
        return self._page

    @property
    def total_items(self) -> int:
        return self._total_items

    @property
    def selected_index(self) -> int:
        return self._selected_index

    @property
    def selected_indices(self) -> tuple[int, ...]:
        return tuple(sorted(self._selected_indices))

    @property
    def has_explicit_selection(self) -> bool:
        return self._selection_anchor >= 0

    def stop_autoplay(self) -> None:
        self.autoplay_button.setChecked(False)

    def _autoplay_toggled(self, enabled: bool) -> None:
        self.autoplay_button.setText("停止姿勢巡覽" if enabled else "姿勢自動巡覽")
        self.autoBrowseChanged.emit(enabled)

    def set_tables(self, tables: Any) -> None:
        previous = self._table_id
        with QSignalBlocker(self.table_combo):
            self.table_combo.clear()
            for table in tables:
                self.table_combo.addItem(str(value(table, "label", "身體圖表")), str(value(table, "id", "")))
                self.table_combo.setItemData(self.table_combo.count() - 1,
                    "\n".join(str(path) for path in value(table, "source_paths", ())), Qt.ItemDataRole.ToolTipRole)
                self.table_combo.setItemData(self.table_combo.count() - 1, int(value(table, "frame_count", 0)), Qt.ItemDataRole.UserRole + 1)
            self.table_combo.setCurrentIndex(max(0, self.table_combo.findData(previous)))
        self._table_changed(self.table_combo.currentIndex())

    def select_table(self, table_id: str) -> None:
        found = self.table_combo.findData(table_id)
        if found >= 0 and self.table_combo.currentIndex() != found:
            self.table_combo.setCurrentIndex(found)

    def _table_changed(self, index: int) -> None:
        self.stop_autoplay()
        self._table_id = str(self.table_combo.itemData(index) or "")
        self._page = 0
        self._total_pages = 0
        self._total_items = int(self.table_combo.itemData(index, Qt.ItemDataRole.UserRole + 1) or 0)
        self._total_pages = (self._total_items + self.PAGE_SIZE - 1) // self.PAGE_SIZE
        self._selected_index = -1
        self._selected_indices.clear()
        self._selection_anchor = -1
        self.selectionChanged.emit(self._table_id, ())
        self.tableChanged.emit(self._table_id)
        self.set_busy()
        if self._table_id:
            self.pageRequested.emit(self._table_id, 0)

    def request_page(self, page: int) -> None:
        if self._table_id and 0 <= page < self._total_pages:
            self.set_busy()
            self.pageRequested.emit(self._table_id, page)

    def set_busy(self) -> None:
        for tile in self.tiles:
            tile.setEnabled(False)
            tile.setIcon(QIcon())
            tile.setText("")
            tile.setProperty("image_index", None)
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)
        self.page_label.setText("讀取原始姿勢…" if self._table_id else "選擇角色後顯示")

    def set_error(self, message: str) -> None:
        self.page_label.setText("無法讀取此頁")
        self.page_label.setToolTip(message)

    def set_page(self, page: Any) -> None:
        self._page = int(value(page, "page", 0))
        self._total_pages = int(value(page, "total_pages", 0))
        cells = tuple(value(page, "items", ()))
        for position, tile in enumerate(self.tiles):
            cell = cells[position] if position < len(cells) else None
            index = value(cell, "image_index")
            tile.setProperty("image_index", index)
            tile.setEnabled(index is not None)
            tile.setText(str(index) if index is not None else "")
            pixmap = _image_to_pixmap(value(cell, "thumbnail"))
            tile.setIcon(QIcon(pixmap) if not pixmap.isNull() else QIcon())
            status = str(value(cell, "status", ""))
            tooltip = [f"原始 IMG #{index}" if index is not None else "", status]
            tooltip.extend(str(note) for note in value(cell, "notes", ()))
            tooltip.extend(str(path) for path in value(cell, "source_paths", ()))
            tile.setToolTip("\n".join(part for part in tooltip if part))
            tile.setAccessibleName(f"原始姿勢 IMG {index}，{status}" if index is not None else "頁面空位")
            self._style_tile(tile)
        total = int(value(page, "total_items", 0))
        self._total_items = total
        self.autoplay_button.setEnabled(total > 0)
        self.index_jump.setMaximum(max(0, total - 1, self._selected_index))
        self.index_jump.setEnabled(total > 0)
        self.page_label.setText(f"{self._page + 1}/{max(1, self._total_pages)} · {total} 張")
        self.previous_button.setEnabled(self._page > 0)
        self.next_button.setEnabled(self._page + 1 < self._total_pages)

    def set_selected(self, table_id: str, image_index: int) -> None:
        self._selected_index = image_index if table_id == self._table_id else -1
        if self._selected_index >= 0:
            with QSignalBlocker(self.index_jump):
                self.index_jump.setMaximum(max(self.index_jump.maximum(), image_index))
                self.index_jump.setValue(image_index)
        for tile in self.tiles:
            self._style_tile(tile)

    def _style_tile(self, tile: QToolButton) -> None:
        selected = tile.property("image_index") in self._selected_indices
        if not self.has_explicit_selection:
            selected = tile.property("image_index") == self._selected_index
        tile.setStyleSheet("QToolButton {border: 2px solid #6593b5; background:#e2eef7; padding:1px;}" if selected else
                           "QToolButton {border:1px solid #d6e1eb; background:#fbfcfe; padding:2px;}")

    def _choose(self, tile: QToolButton, modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> None:
        index = tile.property("image_index")
        if index is not None:
            self.stop_autoplay()
            index = int(index)
            if modifiers & Qt.KeyboardModifier.ShiftModifier and self._selection_anchor >= 0:
                selected = set(range(min(self._selection_anchor, index), max(self._selection_anchor, index) + 1))
                self._selected_indices = (self._selected_indices | selected if modifiers & Qt.KeyboardModifier.ControlModifier else selected)
            elif modifiers & Qt.KeyboardModifier.ControlModifier:
                if index in self._selected_indices:
                    self._selected_indices.remove(index)
                else:
                    self._selected_indices.add(index)
                self._selection_anchor = index
            else:
                self._selected_indices = {index}
                self._selection_anchor = index
            self.set_selected(self._table_id, index)
            self.selectionChanged.emit(self._table_id, self.selected_indices)
            self.poseSelected.emit(self._table_id, index)

    def jump_to_index(self) -> None:
        if not self._table_id or not self._total_pages:
            return
        self.index_jump.interpretText()
        index = self.index_jump.value()
        self.stop_autoplay()
        self._selected_indices = {index}
        self._selection_anchor = index
        self._selected_index = index
        target = index // self.PAGE_SIZE
        if target != self._page:
            self.request_page(target)
        self.selectionChanged.emit(self._table_id, self.selected_indices)
        self.set_selected(self._table_id, index)
        self.poseSelected.emit(self._table_id, index)

    def toggle_expanded(self) -> None:
        if self._expanded_dialog is not None:
            self._expanded_dialog.close()
            return
        self._original_parent = self.parentWidget()
        self._original_layout = self._original_parent.layout() if self._original_parent is not None else None
        self._original_index = self._original_layout.indexOf(self) if self._original_layout is not None else 0
        if self._original_layout is not None:
            self._original_layout.removeWidget(self)
        dialog = QDialog(self.window())
        dialog.setObjectName("expandedPoseGallery")
        dialog.setWindowTitle("全部原始姿勢圖庫")
        dialog.resize(580, 720)
        dialog.setMinimumSize(570, 680)
        panel = QVBoxLayout(dialog)
        panel.setContentsMargins(16, 14, 16, 14)
        panel.addWidget(self)
        self._expanded_dialog = dialog
        self.expand_button.setText("收起")
        dialog.finished.connect(self._restore_compact)
        dialog.show()
        dialog.raise_()

    def _restore_compact(self, result: int = 0) -> None:
        dialog = self._expanded_dialog
        if dialog is None:
            return
        self._expanded_dialog = None
        dialog.layout().removeWidget(self)
        self.setParent(self._original_parent)
        if self._original_layout is not None:
            self._original_layout.insertWidget(self._original_index, self)
        self.expand_button.setText("放大")
        self.show()
        dialog.deleteLater()
