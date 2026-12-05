"""Embedded, temporary pose-outfit selector; it never participates in workspace layout."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)


PREVIEW_ROLE = Qt.ItemDataRole.UserRole + 1
STATUS_ROLE = Qt.ItemDataRole.UserRole + 2


class _OutfitRow(QStyledItemDelegate):
    HEIGHT = 78

    def sizeHint(self, option, index):
        return QSize(360, self.HEIGHT)

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setClipRect(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        row = option.rect.adjusted(2, 3, -3, -3)
        painter.setPen(QPen(QColor("#6c9cbd" if selected else "#cbdbe7"), 2 if selected else 1))
        painter.setBrush(QColor("#edf5fb" if selected else "#ffffff"))
        painter.drawRoundedRect(row, 5, 5)
        preview = QRect(row.left() + 7, row.top() + 5, 70, row.height() - 10)
        painter.fillRect(preview, QColor("#eef4f8"))
        pixmap = index.data(PREVIEW_ROLE)
        if isinstance(pixmap, QPixmap) and not pixmap.isNull():
            size = pixmap.size().scaled(preview.size(), Qt.AspectRatioMode.KeepAspectRatio)
            destination = QRect(preview.center().x() - size.width() // 2,
                                preview.center().y() - size.height() // 2, size.width(), size.height())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawPixmap(destination, pixmap)
        else:
            painter.setPen(QColor("#94a7b7"))
            status = index.data(STATUS_ROLE)
            painter.drawText(preview, Qt.AlignmentFlag.AlignCenter,
                             "待核實" if status == "unresolved" else "未讀取" if status == "unavailable" else "空白" if status == "empty" else "…")
        font = QFont(option.font)
        font.setPixelSize(9)
        painter.setFont(font)
        painter.setPen(QColor("#4e6a80"))
        painter.drawText(preview.adjusted(2, 1, -2, -1), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft, "0")
        painter.setFont(option.font)
        painter.setPen(QColor("#3e5b72" if option.state & QStyle.StateFlag.State_Enabled else "#8193a2"))
        text = QRect(preview.right() + 13, row.top() + 5,
                     max(1, row.right() - preview.right() - 45), row.height() - 10)
        painter.drawText(text, Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, str(index.data() or ""))
        circle = QRect(row.right() - 23, row.center().y() - 6, 12, 12)
        painter.setPen(QPen(QColor("#6c9cbd" if selected else "#bdcedc"), 1))
        painter.setBrush(QColor("#6c9cbd" if selected else "#ffffff"))
        painter.drawEllipse(circle)
        painter.restore()


class PoseOutfitOverlay(QFrame):
    """A central-widget child, with visible-row requests and Escape priority."""
    previewsRequested = Signal(object)
    applyRequested = Signal(object, str)
    closed = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("poseOutfitOverlay")
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setStyleSheet("QFrame#poseOutfitOverlay {background:#f7f9fc; border:1px solid #bfcfdd; border-radius:7px;}")
        self.setMinimumSize(320, 260)
        self._options: dict[tuple[str, str], dict[str, Any]] = {}
        self._items: dict[tuple[str, str], QListWidgetItem] = {}
        self._last_visible: tuple[tuple[str, str], ...] = ()
        self._name_edited = False
        self._previous_focus: QWidget | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 11)
        layout.setSpacing(8)
        self.explanation = QLabel("專屬服裝只影響原始姿勢的縮圖與主畫面；不改右側即時衣櫃。")
        self.explanation.setWordWrap(True)
        self.explanation.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.explanation)
        self.options = QListWidget()
        self.options.setObjectName("poseOutfitOptions")
        self.options.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.options.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.options.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.options.setUniformItemSizes(True)
        self.options.setItemDelegate(_OutfitRow(self.options))
        self.options.setStyleSheet("QListWidget {background:transparent; border:none; padding:0;} QListWidget::item {padding:0; margin:0;}")
        self.options.currentItemChanged.connect(self._selection_changed)
        self.options.verticalScrollBar().valueChanged.connect(self._queue_visible)
        self.options.viewport().installEventFilter(self)
        layout.addWidget(self.options, 1)
        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("poseOutfitName")
        self.name_edit.setMaxLength(200)
        self.name_edit.setPlaceholderText("專屬服裝名稱")
        self.name_edit.textEdited.connect(lambda: setattr(self, "_name_edited", True))
        layout.addWidget(self.name_edit)
        self.note = QLabel("預覽使用目前角色的原始姿勢 0；依角色與職業保存。")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.note)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.close_button = QPushButton("關閉")
        self.close_button.setToolTip("關閉 · Esc")
        self.close_button.clicked.connect(self.close)
        buttons.addWidget(self.close_button)
        self.save_button = QPushButton("儲存並使用")
        self.save_button.clicked.connect(self._apply)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)
        self._visible_timer = QTimer(self)
        self._visible_timer.setSingleShot(True)
        self._visible_timer.timeout.connect(self._emit_visible)
        QApplication.instance().installEventFilter(self)
        self.hide()

    def set_options(self, options: list[dict[str, Any]], default_name: str = "專屬服裝", *, preserve: bool = False) -> None:
        selected = self.selected_key() if preserve else None
        scroll = self.options.verticalScrollBar().value() if preserve else 0
        name = self.name_edit.text() if preserve else default_name
        edited = self._name_edited if preserve else False
        previews = {key: (item.data(PREVIEW_ROLE), item.data(STATUS_ROLE), item.toolTip()) for key, item in self._items.items()} if preserve else {}
        self._options = {tuple(option["key"]): dict(option) for option in options}
        self._items.clear()
        self._last_visible = ()
        self._name_edited = edited
        self.options.clear()
        self.name_edit.setText(name)
        for key, option in self._options.items():
            item = QListWidgetItem(str(option["label"]))
            item.setData(Qt.ItemDataRole.UserRole, key)
            available = bool(option.get("available", True))
            item.setData(STATUS_ROLE, "pending" if available else "unresolved")
            item.setToolTip(str(option["label"]) + "\n原始姿勢索引 0；選取預覽不會修改衣櫃或目前動作。\n" + str(option.get("detail", "")))
            if not available:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
            item.setSizeHint(QSize(360, _OutfitRow.HEIGHT))
            self.options.addItem(item)
            self._items[key] = item
            if available and key in previews and previews[key][0] is not None:
                item.setData(PREVIEW_ROLE, previews[key][0])
                item.setData(STATUS_ROLE, previews[key][1])
                item.setToolTip(previews[key][2])
        target = self._items.get(selected) if selected is not None else None
        if target is None:
            target = next((item for item in self._items.values() if item.flags() & Qt.ItemFlag.ItemIsEnabled), None)
        self.options.setCurrentItem(target)
        if preserve:
            self.name_edit.setText(name)
            self._name_edited = edited
        self.options.verticalScrollBar().setValue(scroll)
        self.save_button.setEnabled(self.selected_key() is not None)
        self._queue_visible()

    def selected_key(self) -> tuple[str, str] | None:
        item = self.options.currentItem()
        return tuple(item.data(Qt.ItemDataRole.UserRole)) if item is not None and item.flags() & Qt.ItemFlag.ItemIsEnabled else None

    def _selection_changed(self, item, previous=None):
        self.save_button.setEnabled(self.selected_key() is not None)
        if item is not None and not self._name_edited:
            option = self._options.get(tuple(item.data(Qt.ItemDataRole.UserRole)), {})
            self.name_edit.setText(str(option.get("name") or "專屬服裝"))

    def _apply(self):
        key = self.selected_key()
        if key is not None:
            self.applyRequested.emit(key, self.name_edit.text().strip() or "專屬服裝")

    def set_preview(self, key: tuple[str, str], pixmap: QPixmap, tooltip: str = "", status: str = "ready") -> None:
        item = self._items.get(tuple(key))
        if item is not None:
            item.setData(PREVIEW_ROLE, pixmap)
            item.setData(STATUS_ROLE, status)
            if tooltip:
                item.setToolTip(tooltip)
            self.options.viewport().update()

    def clear_preview(self, key: tuple[str, str]) -> None:
        item = self._items.get(tuple(key))
        if item is not None:
            item.setData(PREVIEW_ROLE, None)
            item.setData(STATUS_ROLE, "pending")

    def visible_keys(self) -> tuple[tuple[str, str], ...]:
        if not self.isVisible() or not self.options.count():
            return ()
        viewport = self.options.viewport()
        index = self.options.indexAt(QPoint(4, 4))
        first = max(0, index.row() if index.isValid() else self.options.verticalScrollBar().value() // _OutfitRow.HEIGHT)
        result = []
        for row in range(first, min(self.options.count(), first + viewport.height() // _OutfitRow.HEIGHT + 2)):
            item = self.options.item(row)
            if self.options.visualItemRect(item).intersects(viewport.rect()):
                result.append(tuple(item.data(Qt.ItemDataRole.UserRole)))
        return tuple(result)

    def _queue_visible(self, *args):
        self._visible_timer.start(0)

    def _emit_visible(self):
        keys = self.visible_keys()
        if keys != self._last_visible:
            self._last_visible = keys
            self.previewsRequested.emit(keys)

    def showEvent(self, event):
        self._previous_focus = QApplication.focusWidget()
        super().showEvent(event)
        self._queue_visible()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._queue_visible()

    def closeEvent(self, event):
        self._visible_timer.stop()
        super().closeEvent(event)
        self.closed.emit()
        if self._previous_focus is not None and self._previous_focus.isVisible():
            self._previous_focus.setFocus()

    def eventFilter(self, watched, event):
        if (self.isVisible() and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and event.key() == Qt.Key.Key_Escape):
            focused = QApplication.focusWidget()
            if focused is not None and focused.window() is self.window():
                event.accept()
                if event.type() == QEvent.Type.KeyPress:
                    self.close()
                return True
        if watched is self.options.viewport() and event.type() == QEvent.Type.Resize:
            self._queue_visible()
        return super().eventFilter(watched, event)
