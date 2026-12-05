"""Read-only paging over native icon tables without assigning them to skills."""
from typing import Any

from PySide6.QtCore import QSize, Qt, QSignalBlocker, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QToolButton, QVBoxLayout

from .preview import _image_to_pixmap, value


class LocalIconIndexDialog(QDialog):
    pageRequested = Signal(str, int)
    PAGE_SIZE = 32

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("本機圖示索引")
        self.resize(640, 470)
        self.setMinimumSize(560, 410)
        layout = QVBoxLayout(self)
        title = QLabel("本機原始圖示 · 尚未對應技能")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        self.atlas_combo = QComboBox()
        self.atlas_combo.setMinimumContentsLength(18)
        self.atlas_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.atlas_combo.currentIndexChanged.connect(self._atlas_changed)
        layout.addWidget(self.atlas_combo)
        self.status = QLabel("正在讀取本機圖示表…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.grid = QGridLayout()
        self.grid.setSpacing(6)
        layout.addLayout(self.grid, 1)
        self.tiles: list[QToolButton] = []
        self.source_note = QLabel("這是圖片表索引；尚未取得技能對應，不會自動套用到所選技能。")
        self.source_note.setWordWrap(True)
        layout.addWidget(self.source_note)
        footer = QHBoxLayout()
        self.previous = QPushButton("上一頁")
        self.previous.clicked.connect(lambda: self.pageRequested.emit(self.atlas_combo.currentData() or "", self._page - 1))
        footer.addWidget(self.previous)
        self.page_label = QLabel("—")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        footer.addWidget(self.page_label, 1)
        self.next = QPushButton("下一頁")
        self.next.clicked.connect(lambda: self.pageRequested.emit(self.atlas_combo.currentData() or "", self._page + 1))
        footer.addWidget(self.next)
        close = QPushButton("關閉")
        close.clicked.connect(self.close)
        footer.addWidget(close)
        layout.addLayout(footer)
        self._page = 0

    def _atlas_changed(self, index: int):
        if index >= 0:
            self.atlas_combo.setToolTip(str(self.atlas_combo.itemData(index, Qt.ItemDataRole.ToolTipRole) or ""))
            self.pageRequested.emit(str(self.atlas_combo.itemData(index)), 0)

    def _clear_page(self):
        while self.grid.count():
            widget = self.grid.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.tiles.clear()
        self.source_note.setText("這是圖片表索引；尚未取得技能對應，不會自動套用到所選技能。")
        self.source_note.setToolTip("")
        self.page_label.setText("—")

    def reset(self):
        with QSignalBlocker(self.atlas_combo):
            self.atlas_combo.clear()
        self.atlas_combo.setToolTip("")
        self.set_busy("正在讀取本機圖示表…")

    def set_atlases(self, atlases):
        with QSignalBlocker(self.atlas_combo):
            self.atlas_combo.clear()
            for atlas in atlases:
                self.atlas_combo.addItem(str(value(atlas, "label", value(atlas, "entry_name", "圖示表"))), str(value(atlas, "id", "")))
                self.atlas_combo.setItemData(self.atlas_combo.count() - 1,
                    "\n".join(map(str, value(atlas, "source_paths", ()))), Qt.ItemDataRole.ToolTipRole)
        if self.atlas_combo.count():
            self._atlas_changed(0)
        else:
            self.set_error("目前角色尚未找到可核對的本機圖示表。")

    def set_busy(self, message="正在讀取本機圖示索引…"):
        self._clear_page()
        self.status.setText(message)
        self.previous.setEnabled(False)
        self.next.setEnabled(False)

    def set_error(self, message):
        self.set_busy(message)

    def set_page(self, page: Any):
        self._clear_page()
        self._page = int(value(page, "page", 0))
        total_pages = int(value(page, "total_pages", 1))
        total = int(value(page, "total_items", 0))
        for position, cell in enumerate(value(page, "items", ())):
            tile = QToolButton()
            tile.setFixedSize(54, 62)
            tile.setIconSize(QSize(32, 32))
            tile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            pixmap = _image_to_pixmap(value(cell, "thumbnail")) if value(cell, "status") == "ok" else None
            if pixmap is not None and not pixmap.isNull():
                tile.setIcon(QIcon(pixmap))
            index = value(cell, "image_index")
            tile.setText(f"#{index}" if isinstance(index, int) else "未核對")
            tile.setProperty("image_index", index)
            tile.setToolTip("IMG " + str(index) + " · 尚未對應技能\n" + "\n".join(map(str, (*value(cell, "source_paths", ()), *value(cell, "notes", ())))))
            tile.setAccessibleName("本機圖示 IMG " + str(index) + "，尚未對應技能")
            tile.clicked.connect(lambda checked=False, text=tile.toolTip(): self._inspect(text))
            self.grid.addWidget(tile, position // 8, position % 8)
            self.tiles.append(tile)
        self.status.setText(f"本機圖示 {total} 張 · 尚未對應技能 · 僅供檢視")
        self.page_label.setText(f"{self._page + 1} / {max(1, total_pages)}")
        self.previous.setEnabled(self._page > 0)
        self.next.setEnabled(self._page + 1 < total_pages)

    def _inspect(self, text):
        self.source_note.setText(text.splitlines()[0])
        self.source_note.setToolTip(text)
