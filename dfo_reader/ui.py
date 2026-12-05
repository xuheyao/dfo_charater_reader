"""Desktop resource viewer and a separate local action/wardrobe workspace."""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from copy import deepcopy
from dataclasses import replace
import inspect
import json
import logging
import ntpath
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRunnable, QSettings, QSignalBlocker, QSize, QStandardPaths, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QDoubleSpinBox, QGridLayout, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSlider, QSpinBox, QSplitter, QStackedWidget, QStyle, QStyleOptionButton, QTabWidget, QTextEdit, QToolButton, QVBoxLayout, QWidget,
)

from . import action_projects as projects
from . import wardrobe_state as wardrobe_states
from .job_outfits import default_for_job, options_for_character
from .pose_browser import PoseBrowser
from .skill_learning import SkillLearningPanel
from .local_icon_index import LocalIconIndexDialog
from .pose_outfit_overlay import PoseOutfitOverlay
from .preview import PreviewWidget, _image_to_pixmap, display_duration_ms, layer_kind, value
from .studio_panels import WardrobePanel
from .timeline import TimelineWidget


DEFAULT_ROOT = r"\\MACOOFI-4060\ssd-source (D)\dfo\DFO"
LOGGER = logging.getLogger(__name__)
PLAYBACK_LABELS = {
    "playable_recording": "錄製可播", "playable_animation": "動畫可播",
    "recording_pending": "錄製待核實", "recording_unsupported": "錄製未支援",
    "image_candidate": "候選貼圖", "metadata_only": "資料說明",
}
# Keep the source-view policy in one place; local copies retain outfit overlays.
SOURCE_SKILL_FIXED_OUTFIT = True


def _interface_font() -> QFont:
    families = QFontDatabase.families()
    preferred = "Microsoft JhengHei UI"
    if preferred not in families:
        # Qt's offscreen backend may not enumerate Windows fonts. Register the
        # installed system font in that case; do not redistribute font files.
        font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msjh.ttc"
        if font_path.is_file():
            QFontDatabase.addApplicationFont(str(font_path))
            families = QFontDatabase.families()
    for candidate in (preferred, "Microsoft YaHei UI", "Noto Sans CJK TC", "PingFang TC"):
        if candidate in families:
            return QFont(candidate, 10)
    return QApplication.font()


class _Cancelled(Exception):
    pass


class _CheckBox(QCheckBox):
    """Keep checked state explicit with stylesheet indicators."""

    def paintEvent(self, event: Any) -> None:
        super().paintEvent(event)
        if self.isChecked():
            option = QStyleOptionButton()
            self.initStyleOption(option)
            rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = QColor("#ffffff") if self.isEnabled() else QColor("#91a2b2")
            pen = QPen(color, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawLine(rect.left() + 3, rect.center().y(), rect.left() + 6, rect.center().y() + 3)
            painter.drawLine(rect.left() + 6, rect.center().y() + 3, rect.right() - 3, rect.top() + 4)


class _WorkerSignals(QObject):
    progress = Signal(str)
    partial = Signal(object)
    result = Signal(object)
    error = Signal(str)
    finished = Signal()


class _ReadWorker(QRunnable):
    """Service calls stay off the GUI thread; progress is also a cancellation point."""

    def __init__(self, function: Callable[[Callable[..., None]], Any]) -> None:
        super().__init__()
        self.signals = _WorkerSignals()
        self.cancelled = threading.Event()
        self.function = function

    def cancel(self) -> None:
        self.cancelled.set()

    def _progress(self, *parts: Any, **kwargs: Any) -> None:
        if self.cancelled.is_set():
            raise _Cancelled()
        message = " · ".join(str(part) for part in parts if part is not None)
        if message:
            self.signals.progress.emit(message)

    def run(self) -> None:
        try:
            if self.cancelled.is_set():
                return
            result = self.function(self._progress)
            if not self.cancelled.is_set():
                try:
                    self.signals.result.emit(result)
                except RuntimeError:
                    return
        except _Cancelled:
            pass
        except Exception as exc:  # Expected resource errors are explained in the interface.
            if not self.cancelled.is_set():
                LOGGER.exception("Resource read failed")
                try:
                    self.signals.error.emit(str(exc) or "讀取失敗，請確認資料夾與檔案可用。")
                except RuntimeError:
                    pass
        finally:
            try:
                self.signals.finished.emit()
            except RuntimeError:
                # The application may have closed while a network read was
                # finishing; Qt has already disposed of its signal objects.
                pass


def _label(text: str = "", object_name: str = "", *, wrap: bool = False) -> QLabel:
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setWordWrap(wrap)
    if object_name:
        result.setObjectName(object_name)
    return result


STYLE = """
QMainWindow, QWidget#appRoot { background: #f3f5f8; color: #28384b; }
QWidget { color: #28384b; font-size: 13px; }
QDialog { background: #f7f9fc; }
QFileDialog QListView, QFileDialog QTreeView { background: #ffffff; color: #3a526b; border: 1px solid #d6e0ea; selection-background-color: #e0edf6; selection-color: #265779; }
QFileDialog QHeaderView::section { background: #edf3f8; color: #60778c; border: none; padding: 5px; }
QLabel#muted, QLabel#sourceCaption, QLabel#scanStatus { color: #6e7f91; font-size: 12px; }
QFrame#sidebar { background: #ffffff; border: 1px solid #d8e0e9; border-radius: 9px; }
QLabel#sectionTitle { font-size: 12px; font-weight: 600; color: #60738a; }
QLabel#clipTitle { font-size: 16px; font-weight: 650; color: #2b425a; }
QLabel#clipSubtitle { color: #74849a; font-size: 12px; }
QLabel#modeBadge { background: #eaf1f7; border: 1px solid #d0deeb; color: #4b6e89; border-radius: 5px; padding: 4px 8px; font-size: 11px; }
QLabel#modeSummary { color: #788493; font-size: 12px; }
QFrame#viewerFrame { border: 1px solid #d4dde7; border-radius: 7px; background: #f9fafc; }
QWidget#resourceDetailPage { background: #f9fafc; }
QLabel#detailTitle { font-size: 18px; font-weight: 600; color: #52697f; }
QLabel#detailSummary { color: #7b8c9d; font-size: 13px; }
QPlainTextEdit#resourceDetail, QPlainTextEdit#sourcePaths { background: #ffffff; color: #546b82; border: 1px solid #d6e0ea; border-radius: 5px; font-size: 12px; selection-background-color: #c6deef; selection-color: #203c55; padding: 9px; }
QFrame#timelinePanel { background: #ffffff; border: 1px solid #d8e0e9; border-radius: 7px; }
QFrame#wardrobePanel { background: #ffffff; border: 1px solid #d8e0e9; border-radius: 7px; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: #f0f4f8; color: #708599; padding: 7px 6px; border-bottom: 2px solid transparent; font-size: 12px; }
QTabBar::tab:selected { background: #e6f0f7; color: #365f7f; border-bottom-color: #6f9bb9; }
QSpinBox { background: #ffffff; color: #36536b; border: 1px solid #c7d7e5; border-radius: 4px; padding: 4px 5px; }
QSpinBox:disabled { background: #f2f5f8; color: #98a7b6; }
QLabel#frameReadout { color: #4c6278; font-size: 12px; }
QLabel#timeReadout { color: #62788d; font-size: 12px; }
QLabel#footer { color: #8796a8; font-size: 11px; }
QLineEdit, QComboBox { background: #ffffff; border: 1px solid #ccd8e4; border-radius: 5px; padding: 6px 9px; selection-background-color: #c6deef; selection-color: #203c55; }
QLineEdit:focus, QComboBox:focus { border-color: #729bb9; }
QLineEdit:disabled, QComboBox:disabled { color: #9ba8b6; background: #f0f4f8; border-color: #dfe6ed; }
QLineEdit#rootPath { color: #60758a; font-size: 12px; padding: 7px 9px; }
QComboBox { min-height: 18px; padding-right: 23px; }
QComboBox::drop-down { width: 22px; border: none; }
QComboBox QAbstractItemView { background: #ffffff; color: #3a526b; selection-background-color: #deebf5; selection-color: #244c6b; border: 1px solid #c6d6e5; padding: 3px; }
QListWidget { background: #fbfcfe; border: 1px solid #dce4ec; border-radius: 5px; padding: 4px; outline: none; }
QListWidget::item { border-radius: 4px; padding: 9px 8px; margin: 1px 0; color: #50677e; }
QListWidget::item:selected { color: #265779; background: #e0edf6; }
QListWidget::item:hover:!selected { background: #eff5fa; }
QPushButton, QToolButton { background: #ffffff; border: 1px solid #c7d5e3; border-radius: 5px; padding: 6px 11px; color: #4c6780; }
QPushButton:hover, QToolButton:hover { background: #eef5fa; border-color: #8faec6; }
QPushButton:pressed, QToolButton:pressed { background: #dfedf6; }
QPushButton:disabled, QToolButton:disabled { background: #f1f4f8; border-color: #e0e6ed; color: #a2afbd; }
QPushButton#sourceButton { background: #eef5fa; border-color: #c8dce9; color: #466d8b; font-weight: 600; padding: 8px 12px; }
QPushButton#sourceButton:hover { background: #e3eff7; border-color: #93b4cd; }
QPushButton#playButton { background: #5b87a6; border-color: #507b99; color: #ffffff; font-weight: 600; padding: 7px 17px; }
QPushButton#playButton:hover { background: #4c7e9f; }
QPushButton#playButton:disabled { background: #e0e9f0; color: #a0afbd; border-color: #d2dfe9; }
QToolButton { padding: 5px; }
QCheckBox { spacing: 7px; color: #667c91; }
QCheckBox:disabled { color: #a2afbd; }
QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid #b8c9d9; border-radius: 3px; background: #ffffff; }
QCheckBox::indicator:checked { background: #6994b1; border-color: #5b88a7; }
QCheckBox::indicator:disabled { border-color: #d0dbe5; background: #e8eef4; }
QProgressBar { border: none; background: #e5edf4; height: 3px; max-height: 3px; }
QProgressBar::chunk { background: #85aec9; }
QSlider::groove:horizontal { background: #d7e2ec; height: 4px; border-radius: 2px; }
QSlider::handle:horizontal { background: #82a5bf; width: 11px; height: 11px; margin: -4px 0; border-radius: 5px; }
QScrollBar:horizontal { background: #edf2f7; height: 13px; margin: 0; }
QScrollBar::handle:horizontal { background: #b9cad9; min-width: 35px; border-radius: 5px; margin: 2px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar:vertical { background: #edf2f7; width: 11px; margin: 0; }
QScrollBar::handle:vertical { background: #b9cad9; min-height: 30px; border-radius: 4px; margin: 2px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QSplitter::handle { background: #f3f5f8; width: 12px; }
QMenu { background: #ffffff; color: #4b647c; border: 1px solid #ccd9e5; padding: 5px; }
QMenu::item { padding: 7px 18px; border-radius: 3px; }
QMenu::item:selected { background: #e2eef7; color: #2e5878; }
QMenu::item:disabled { color: #a9b4bf; }
QToolTip { color: #3e5c76; background: #ffffff; border: 1px solid #bccfdf; padding: 6px; }
"""


class MainWindow(QMainWindow):
    """System resources are read-only; local actions and outfits are authored separately."""

    def __init__(self, service: Any, root: str | None = None, *, auto_scan: bool = True,
                 settings: QSettings | None = None, library_store: Any | None = None) -> None:
        super().__init__()
        self.service = service
        self.settings = settings or QSettings("DFOResourceReader", "Viewer")
        library_path = (Path(settings.fileName()).parent / "local-library.json" if settings is not None else
                        Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)) /
                        "DFOAnimationViewer" / "local-library.json")
        self.library_store = library_store or projects.LocalLibraryStore(library_path)
        self._library_error = ""
        try:
            self._library = self.library_store.load()
        except (ValueError, OSError) as exc:
            self._library = projects.LocalLibrary()
            self._library_error = f"本機資料無法載入，未覆寫：{exc}"
        self.session_store = wardrobe_states.SessionStateStore(library_path.with_name("wardrobe-session.json"))
        self._session_error = ""
        self._session_dirty = False
        try:
            self._session = wardrobe_states.migrate_legacy_presets(self.session_store.load(), self._library)
        except (ValueError, OSError) as exc:
            self._session = wardrobe_states.SessionState()
            self._session_error = f"已存搭配狀態無法載入，原檔保留：{exc}"
        self._wardrobe_state: Any = None
        self._wardrobe_writable = True
        self._wardrobe_missing: tuple[str, ...] = ()
        self._wardrobe_page_generation = 0
        self._wardrobe_page_worker: _ReadWorker | None = None
        self._thumbnail_generation = 0
        self._pose_page_generation = 0
        self._pose_page_worker: _ReadWorker | None = None
        self._pose_thumb_cache: OrderedDict[int, Any] = OrderedDict()
        self._pose_thumb_bytes = 0
        self._pose_seen_indices: set[int] = set()
        self._pose_preload_table = ""
        self._pose_preload_total = 0
        self._pose_preload_target = 0
        self._pose_requested_page = 0
        self._pose_preload_blocked = False
        self._pose_outfit: dict[str, Any] = {}
        self._pose_template_label = ""
        self._pose_template_generation = 0
        self._pose_option_generation = 0
        self._pose_option_rows: dict[tuple[str, str], dict[str, Any]] = {}
        self._pose_option_visible: tuple[tuple[str, str], ...] = ()
        self._pose_option_workers: dict[tuple[Any, ...], _ReadWorker] = {}
        self._pose_option_cache: OrderedDict[tuple[Any, ...], tuple[QPixmap, str, str]] = OrderedDict()
        self._pose_job_worker: _ReadWorker | None = None
        self._pose_job_rows: dict[tuple[str, str], str] = {}
        self._job_outfit_options: tuple[Any, ...] = ()
        self._job_outfit_resolved: set[str] = set()
        self._job_default_option: Any = None
        try:
            self._wardrobe_modes = json.loads(self.settings.value("wardrobe/selectionModes", "{}", str))
            if not isinstance(self._wardrobe_modes, dict):
                self._wardrobe_modes = {}
        except (TypeError, ValueError):
            self._wardrobe_modes = {}
        self._preset_thumbnail_generation = 0
        self._character_generation = 0
        self._character_worker: _ReadWorker | None = None
        self._background_worker: _ReadWorker | None = None
        self._preload_queue: list[str] = []
        self._first_frame_painted = False
        self._skill_after_first_frame = False
        self._loaded_characters: dict[str, Any] = {}
        self._source_preferences: Any = None
        self._preload_boxes: dict[str, QCheckBox] = {}
        self._pose_browsing = False
        self._pose_browse_index = -1
        self._skill_generation = 0
        self._skill_learning_model: Any = None
        self._skill_worker: _ReadWorker | None = None
        self._icon_index_generation = 0
        self._icon_index_worker: _ReadWorker | None = None
        self._local_action: Any = None
        self._slice_target: tuple[Any, tuple[int, ...]] | None = None
        self._source_ref: Any = None
        self._clipboard: Any = None
        self._pose_insert_duration_ms = 100
        self._pose_tables: tuple[Any, ...] = ()
        self._wardrobe: Any = None
        self._outfit: dict[str, Any] = {}
        self._outfits_by_character: dict[str, dict[str, Any]] = {}
        self._catalog_generation = 0
        self._source_kind = "system"
        self._loaded_action_id = ""
        self._local_render_cache: dict[str, Any] = {}
        self._local_source_clip: Any = None
        self._skill_views: dict[Any, dict[str, Any]] = {}
        self._skill_last_variants: dict[tuple[str, ...], str] = {}
        self._active_skill_key: Any = None
        self._active_skill_root: tuple[str, ...] | None = None
        self._active_skill_route = ""
        self._pending_skill_request: tuple[tuple[str, ...], str] | None = None
        self._scripts_root = self.settings.value("scriptsRoot", "", str)
        self.setWindowTitle("DFO 動畫檢視器")
        self.setFont(_interface_font())
        self.resize(1440, 900)
        self.setMinimumSize(1040, 650)
        self.setStyleSheet(STYLE)
        self._snapshot: Any = None
        self._character: Any = None
        self._job: Any = None
        self._clip: Any = None
        self._frames: tuple[Any, ...] = ()
        self._durations: list[int] = []
        self._starts: list[int] = []
        self._total_ms = 0
        self._position_ms = 0.0
        self._frame_index = 0
        self._speed = 1.0
        self._static_effects_checked = True
        self._replay_effects_checked = True
        self._pose_frozen_table_id: str | None = None
        self._effective_skin_key: Any = None
        self._skin_generation = 0
        self._skin_worker: _ReadWorker | None = None
        self._show_metadata_skills = self.settings.value("view/showMetadataSkills", False, bool)
        self._show_loading_info = self.settings.value("view/showLoadingInfo", True, bool)
        self._auto_play_continuous = self.settings.value("playback/autoPlayContinuous", True, bool)
        self._playing = False
        self._last_tick = 0.0
        self._scan_generation = 0
        self._load_generation = 0
        self._workers: dict[int, _ReadWorker] = {}
        self._loading_states: dict[int, dict[str, Any]] = {}
        self._loading_last_message = ""
        self._loading_last_error = False
        self._loading_retry: Callable[[], None] | None = None
        self._scan_worker: _ReadWorker | None = None
        self._load_worker: _ReadWorker | None = None
        self._closed = False
        self._pool = QThreadPool.globalInstance()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(12)
        self._timer.timeout.connect(self._tick)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(180)
        self._autosave_timer.timeout.connect(self._flush_wardrobe_state)
        self._pose_browse_timer = QTimer(self)
        self._pose_browse_timer.setSingleShot(True)
        self._pose_browse_timer.setInterval(180)
        self._pose_browse_timer.timeout.connect(self._next_pose_preview)
        self._loading_timer = QTimer(self)
        self._loading_timer.setInterval(500)
        self._loading_timer.timeout.connect(self._refresh_loading_info)
        self._build_ui()
        self._runtime_budget_timer = QTimer(self)
        self._runtime_budget_timer.setInterval(2000)
        self._runtime_budget_timer.timeout.connect(self._poll_runtime_budget)
        if callable(getattr(self.service, "runtime_budget_status", None)):
            self._runtime_budget_timer.start()
            self._poll_runtime_budget()
        self._connect_shortcuts()
        QApplication.instance().focusChanged.connect(self._focus_changed)
        self._set_transport_enabled(False)
        self.clothes_check.setEnabled(False)
        self.effects_check.setEnabled(False)
        self.scene_check.setEnabled(False)
        selected_root = root if root is not None else self.settings.value("sourceRoot", DEFAULT_ROOT, str)
        self.root_path.setText(str(selected_root))
        self._update_scripts_button()
        if self._library_error:
            self.edit_status.setText(self._library_error)
        if auto_scan:
            QTimer.singleShot(0, self.scan)

    @property
    def current_frame_index(self) -> int:
        return self._frame_index

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def current_position_ms(self) -> float:
        return self._position_ms

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("appRoot")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(14, 14, 14, 12)
        outer.setSpacing(0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(12)
        outer.addWidget(splitter)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setMinimumWidth(228)
        sidebar.setMaximumWidth(320)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 14, 14, 13)
        side.setSpacing(8)
        self.source_button = QPushButton("資料來源")
        self.source_button.setObjectName("sourceButton")
        self.source_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon))
        self.source_button.clicked.connect(self.show_source_dialog)
        side.addWidget(self.source_button)
        selectors = QHBoxLayout()
        selectors.setSpacing(6)
        character_column = QVBoxLayout()
        character_column.setSpacing(4)
        character_column.addWidget(_label("角色", "sectionTitle"))
        self.character_combo = QComboBox()
        self.character_combo.setObjectName("characterCombo")
        self.character_combo.setPlaceholderText("先開啟資料來源")
        self.character_combo.currentIndexChanged.connect(self._character_changed)
        self.character_combo.setMinimumContentsLength(4)
        self.character_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        character_column.addWidget(self.character_combo)
        selectors.addLayout(character_column, 1)
        job_column = QVBoxLayout()
        job_column.setSpacing(4)
        job_column.addWidget(_label("職業", "sectionTitle"))
        self.job_combo = QComboBox()
        self.job_combo.setObjectName("jobCombo")
        self.job_combo.setPlaceholderText("選擇角色後顯示")
        self.job_combo.currentIndexChanged.connect(self._job_changed)
        self.job_combo.setMinimumContentsLength(4)
        self.job_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        job_column.addWidget(self.job_combo)
        selectors.addLayout(job_column, 1)
        side.addLayout(selectors)
        side.addSpacing(5)
        self.actions_heading = _label("動作資源", "sectionTitle")
        self.actions_heading.hide()
        self.resource_tabs = QTabWidget()
        self.resource_tabs.setObjectName("resourceTabs")
        self.basic_page = QWidget()
        basic_layout = QVBoxLayout(self.basic_page)
        basic_layout.setContentsMargins(0, 6, 0, 0)
        basic_layout.setSpacing(6)
        self.basic_action_list = QListWidget()
        self.basic_action_list.setObjectName("basicActionList")
        self.basic_action_list.setMinimumHeight(65)
        self.basic_action_list.setStyleSheet("QListWidget::item {padding:4px 7px; margin:0;}")
        self.basic_action_list.currentItemChanged.connect(self._basic_action_changed)
        basic_layout.addWidget(self.basic_action_list, 1)
        pose_container = QFrame()
        pose_container.setObjectName("sidebar")
        pose_container.setMinimumWidth(224)
        pose_container_layout = QVBoxLayout(pose_container)
        pose_container_layout.setContentsMargins(9, 10, 9, 10)
        self.pose_browser = PoseBrowser()
        self.pose_browser.pageRequested.connect(self._request_pose_page)
        self.pose_browser.poseSelected.connect(self._gallery_pose_selected)
        self.pose_browser.autoBrowseChanged.connect(self._pose_autoplay_changed)
        self.pose_browser.previewOptionsChanged.connect(self._pose_options_changed)
        self.pose_browser.savedOutfitsRequested.connect(self.show_pose_outfit_template)
        self.pose_browser.tableChanged.connect(self._pose_table_browse_changed)
        self.pose_browser.selectionChanged.connect(self._pose_selection_changed)
        pose_container_layout.addWidget(self.pose_browser, 1)
        pose_scroll = QScrollArea()
        pose_scroll.setObjectName("poseBrowserScroll")
        pose_scroll.setFrameShape(QFrame.Shape.NoFrame)
        pose_scroll.setWidgetResizable(True)
        pose_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        pose_scroll.setMinimumHeight(160)
        pose_scroll.setWidget(pose_container)
        splitter.splitterMoved.connect(lambda *args: self._position_pose_template_overlay())
        self.resource_tabs.addTab(self.basic_page, "基礎動作")
        self.action_list = QListWidget(self)
        self.action_list.setObjectName("actionList")
        self.action_list.setIconSize(QSize(24, 24))
        self.action_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.action_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.action_list.currentItemChanged.connect(self._action_changed)
        self.action_list.hide()
        self.skill_learning = SkillLearningPanel(self)
        self.skill_learning.actionSelected.connect(self._learning_skill_selected)
        self.skill_learning.closeRequested.connect(self._close_skill_learning)
        self.skill_learning.localIconsRequested.connect(self.show_local_icon_index)
        self.local_icon_index = LocalIconIndexDialog(self)
        self.local_icon_index.pageRequested.connect(self._request_local_icon_page)
        self.local_icon_index.finished.connect(self._cancel_local_icon_index)
        self.slice_page = QWidget()
        slice_layout = QVBoxLayout(self.slice_page)
        slice_layout.setContentsMargins(0, 9, 0, 0)
        slice_layout.setSpacing(8)
        slice_layout.addWidget(_label("全部動作切片", "sectionTitle"))
        self.pose_table_combo = QComboBox()
        self.pose_table_combo.setObjectName("poseTableCombo")
        self.pose_table_combo.setMinimumContentsLength(10)
        self.pose_table_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.pose_table_combo.currentIndexChanged.connect(self._pose_table_changed)
        slice_layout.addWidget(self.pose_table_combo)
        self.slice_index = QSpinBox()
        self.slice_index.setObjectName("sliceIndex")
        self.slice_index.setRange(0, 0)
        self.slice_index.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.slice_index.setKeyboardTracking(False)
        self.slice_index.lineEdit().returnPressed.connect(self.show_selected_slice)
        slice_layout.addWidget(self.slice_index)
        self.slice_info = _label("載入角色後可查全部身體圖索引", "muted", wrap=True)
        slice_layout.addWidget(self.slice_info)
        self.slice_preview_button = QPushButton("查看選中切片")
        self.slice_preview_button.setObjectName("previewSliceButton")
        self.slice_preview_button.clicked.connect(self.show_selected_slice)
        slice_layout.addWidget(self.slice_preview_button)
        self.slice_insert_button = QPushButton("加入我的動作 · 選中段之後")
        self.slice_insert_button.setObjectName("insertSliceButton")
        self.slice_insert_button.clicked.connect(self.insert_selected_slice)
        self.slice_insert_button.setEnabled(False)
        slice_layout.addWidget(self.slice_insert_button)
        slice_layout.addWidget(_label("索引供選圖。自動巡覽請用右側原始姿勢欄；巡覽節奏不代表來源動畫時長。", "muted", wrap=True))
        slice_layout.addStretch()
        self.resource_tabs.addTab(self.slice_page, "切片索引")
        local_page = self.local_page = QWidget()
        local_layout = QVBoxLayout(local_page)
        local_layout.setContentsMargins(0, 9, 0, 0)
        local_layout.setSpacing(7)
        self.new_action_button = QPushButton("＋ 新建動作")
        self.new_action_button.setObjectName("newActionButton")
        self.new_action_button.clicked.connect(self.create_local_action)
        local_layout.addWidget(self.new_action_button)
        self.my_action_list = QListWidget()
        self.my_action_list.setObjectName("myActionList")
        self.my_action_list.currentItemChanged.connect(self._my_action_changed)
        local_layout.addWidget(self.my_action_list, 1)
        self.local_name = QLineEdit()
        self.local_name.setObjectName("localActionName")
        self.local_name.setPlaceholderText("動作名稱")
        local_layout.addWidget(self.local_name)
        self.save_action_button = QPushButton("命名並儲存到本機")
        self.save_action_button.setObjectName("saveActionButton")
        self.save_action_button.clicked.connect(self.save_local_action)
        local_layout.addWidget(self.save_action_button)
        local_layout.addWidget(_label("遊戲來源唯讀。Ctrl+D 備份系統動作後，即可編輯自己的版本。", "muted", wrap=True))
        self.resource_tabs.addTab(local_page, "我的動作")
        side.addWidget(self.resource_tabs, 1)
        self.clothes_check = _CheckBox("顯示服裝")
        self.clothes_check.setObjectName("clothesCheck")
        self.clothes_check.setChecked(True)
        self.clothes_check.toggled.connect(self._layers_changed)
        self.effects_check = _CheckBox("顯示技能貼圖")
        self.effects_check.setObjectName("effectsCheck")
        self.effects_check.setChecked(True)
        self.effects_check.toggled.connect(self._layers_changed)
        self.scene_check = _CheckBox("顯示場景")
        self.scene_check.setObjectName("sceneCheck")
        self.scene_check.setChecked(False)
        self.scene_check.setToolTip("顯示來源錄製中的場景與介面圖層；技能預設關閉。")
        self.scene_check.toggled.connect(self._layers_changed)
        self.layer_hint = _label("載入後顯示實際可用圖層", "muted", wrap=True)
        self.action_pose_splitter = QSplitter(Qt.Orientation.Horizontal)
        # Retain the inspection alias; this splitter now contains both complete columns.
        self.basic_splitter = self.action_pose_splitter
        self.action_pose_splitter.setObjectName("actionPoseHorizontalSplitter")
        self.action_pose_splitter.setChildrenCollapsible(False)
        self.action_pose_splitter.setHandleWidth(8)
        self.action_pose_splitter.setStyleSheet("QSplitter#actionPoseHorizontalSplitter::handle:horizontal {background:#e2eaf2; border-left:1px solid #c4d5e3; border-right:1px solid #c4d5e3;} QSplitter#actionPoseHorizontalSplitter::handle:horizontal:hover {background:#a9c7dd;}")
        self.action_pose_splitter.addWidget(sidebar)
        # The scroll container is independent of resource_tabs, including My Actions.
        self.action_pose_splitter.addWidget(pose_scroll)
        widths = self.settings.value("layout/actionPoseHorizontalWidths", [246, 250])
        try:
            widths = [int(width) for width in widths]
            if len(widths) != 2 or any(not 160 <= width <= 4096 for width in widths):
                raise ValueError("Invalid horizontal widths")
        except (TypeError, ValueError):
            widths = [246, 250]
        self.action_pose_splitter.setSizes(widths)
        self.action_pose_splitter.splitterMoved.connect(lambda *args: self.settings.setValue(
            "layout/actionPoseHorizontalWidths", self.action_pose_splitter.sizes()))
        self.action_pose_splitter.splitterMoved.connect(lambda *args: self._position_pose_template_overlay())
        splitter.addWidget(self.action_pose_splitter)

        workspace = QWidget()
        work = QVBoxLayout(workspace)
        work.setContentsMargins(0, 0, 0, 0)
        work.setSpacing(8)
        self.preview_controls = QFrame()
        self.preview_controls.setObjectName("previewOverlayControls")
        self.preview_controls.setStyleSheet("QFrame#previewOverlayControls {background:rgba(248,250,253,235); border:1px solid #d8e3ec; border-radius:6px;}")
        self.preview_controls.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        preview_toolbar = QHBoxLayout(self.preview_controls)
        preview_toolbar.setContentsMargins(6, 5, 6, 5)
        preview_toolbar.setSpacing(8)
        self.zoom_combo = QComboBox()
        self.zoom_combo.setObjectName("zoomCombo")
        self.zoom_combo.setFixedWidth(126)
        self.zoom_combo.addItem("適合視窗", None)
        for amount in (25, 50, 100, 200, 300, 400, 800):
            self.zoom_combo.addItem(f"{amount}%", amount / 100)
        self.zoom_combo.currentIndexChanged.connect(lambda: self._set_preview_zoom(self.zoom_combo.currentData()))
        self.pixel_button = QPushButton("1:1")
        self.pixel_button.setFixedWidth(46)
        self.pixel_button.setToolTip("以原始像素大小檢視")
        self.pixel_button.clicked.connect(self._reset_pixel_view)
        self.zoom_combo.activated.connect(lambda index: self._set_preview_zoom(self.zoom_combo.itemData(index)))
        self.variant_label = _label("來源", "muted")
        preview_toolbar.addWidget(self.variant_label)
        self.variant_combo = QComboBox()
        self.variant_combo.setObjectName("skillSourceVariant")
        self.variant_combo.setFixedWidth(226)
        self.variant_combo.setMinimumContentsLength(8)
        self.variant_combo.currentIndexChanged.connect(self._main_variant_changed)
        preview_toolbar.addWidget(self.variant_combo)
        self.variant_label.hide()
        self.variant_combo.hide()
        preview_toolbar.addStretch()
        self.skill_button = QToolButton()
        self.skill_button.setObjectName("skillLearningButton")
        self.skill_button.setText("技能")
        self.skill_button.setIcon(self._default_skill_icon())
        self.skill_button.setIconSize(QSize(18, 18))
        self.skill_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.skill_button.setToolTip("技能 · 開啟目前職業的技能；入口使用通用標記，各技能圖示的來源可在卡片查看。")
        self.skill_button.setFixedHeight(28)
        self.skill_button.setCheckable(True)
        self.skill_button.clicked.connect(lambda checked: self.show_skill_learning() if checked else self._close_skill_learning())
        preview_toolbar.addWidget(self.skill_button)
        self.wardrobe_toggle = QToolButton()
        self.wardrobe_toggle.setObjectName("wardrobeToggle")
        self.wardrobe_toggle.setText("時裝")
        self.wardrobe_toggle.setFixedHeight(28)
        self.wardrobe_toggle.setCheckable(True)
        self.wardrobe_toggle.setChecked(True)
        self.wardrobe_toggle.setArrowType(Qt.ArrowType.DownArrow)
        self.wardrobe_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.wardrobe_toggle.toggled.connect(self._toggle_wardrobe)
        preview_toolbar.addWidget(self.wardrobe_toggle)
        self.checker_check = _CheckBox("棋盤背景")
        self.checker_check.setChecked(True)
        self.checker_check.toggled.connect(lambda checked: self.preview.set_checker(checked))
        self.origin_check = _CheckBox("原點參考線")
        self.origin_check.setChecked(True)
        self.origin_check.toggled.connect(lambda checked: self.preview.set_origin(checked))
        self.view_button = QToolButton()
        self.view_button.setObjectName("viewControlsButton")
        self.view_button.setText("檢視設定")
        self.view_button.setFixedHeight(28)
        self.view_button.clicked.connect(self._show_view_controls)
        preview_toolbar.addWidget(self.view_button)
        self.view_controls = QFrame(self, Qt.WindowType.Popup)
        self.view_controls.setObjectName("verticalViewControls")
        self.view_controls.setFixedWidth(226)
        self.view_controls.setStyleSheet("QFrame#verticalViewControls {background:#ffffff; border:1px solid #cbdbe7; border-radius:6px;}")
        view_layout = QVBoxLayout(self.view_controls)
        view_layout.setContentsMargins(14, 12, 14, 12)
        view_layout.setSpacing(9)
        view_layout.addWidget(_label("檢視設定", "sectionTitle"))
        for control in (self.clothes_check, self.effects_check, self.scene_check,
                        self.checker_check, self.origin_check):
            view_layout.addWidget(control)
        view_layout.addWidget(_label("技能貼圖混合 · 預覽近似", "sectionTitle"))
        self.effect_blend_combo = QComboBox()
        self.effect_blend_combo.setObjectName("effectBlendPreview")
        self.effect_blend_combo.addItem("修正預覽 · 發光／局部拼合", "screen")
        self.effect_blend_combo.addItem("原始顯示", "rgba")
        self.effect_blend_combo.setToolTip("修正預覽包含發光合成及已核對來源的局部拼合；原始顯示保留原始 RGBA 與繪製矩形。修正是顯示近似，不改來源像素、座標或時間。")
        self.effect_blend_combo.currentIndexChanged.connect(lambda: self.preview.set_effect_composition(self.effect_blend_combo.currentData()))
        view_layout.addWidget(self.effect_blend_combo)
        self.dark_background_check = _CheckBox("深色背景 · 觀察發光")
        self.dark_background_check.toggled.connect(lambda checked: self.preview.set_dark_background(checked))
        view_layout.addWidget(self.dark_background_check)
        view_layout.addWidget(_label("整幅畫面縮放", "muted"))
        self.zoom_combo.setFixedWidth(196)
        view_layout.addWidget(self.zoom_combo)
        self.pixel_button.setFixedWidth(196)
        self.pixel_button.setText("1:1 原始像素")
        view_layout.addWidget(self.pixel_button)
        view_layout.addWidget(self.layer_hint)
        self.runtime_settings_button = QPushButton("播放與資源設定…")
        self.runtime_settings_button.setObjectName("runtimeSettingsButton")
        self.runtime_settings_button.clicked.connect(self.show_runtime_settings)
        view_layout.addWidget(self.runtime_settings_button)

        viewer_frame = QFrame()
        viewer_frame.setObjectName("viewerFrame")
        viewer_layout = QHBoxLayout(viewer_frame)
        viewer_layout.setContentsMargins(1, 1, 1, 1)
        viewer_layout.setSpacing(9)
        self.viewer_stack = QStackedWidget()
        self.preview = PreviewWidget()
        self.preview.set_effect_composition(self.effect_blend_combo.currentData())
        self.preview.cameraChanged.connect(self._preview_camera_changed)
        self.preview.imageReadError.connect(self._preview_image_read_error)
        self.preview.framePainted.connect(self._preview_frame_painted, Qt.ConnectionType.QueuedConnection)
        self.viewer_stack.addWidget(self.preview)
        self.detail_page = QWidget()
        self.detail_page.setObjectName("resourceDetailPage")
        detail_layout = QVBoxLayout(self.detail_page)
        detail_layout.setContentsMargins(40, 25, 40, 25)
        detail_layout.setSpacing(12)
        detail_layout.addStretch()
        self.detail_title = _label("此項目尚無可播放序列", "detailTitle")
        self.detail_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        detail_layout.addWidget(self.detail_title)
        self.detail_summary = _label("來源與詳細說明可由「資料來源」查看。", "detailSummary", wrap=True)
        self.detail_summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
        detail_layout.addWidget(self.detail_summary)
        detail_button_row = QHBoxLayout()
        detail_button_row.addStretch()
        detail_source_button = QPushButton("查看資料來源")
        detail_source_button.clicked.connect(self.show_source_dialog)
        detail_button_row.addWidget(detail_source_button)
        detail_button_row.addStretch()
        detail_layout.addLayout(detail_button_row)
        detail_layout.addStretch()
        self.viewer_stack.addWidget(self.detail_page)
        preview_host = QWidget()
        preview_grid = QGridLayout(preview_host)
        preview_grid.setContentsMargins(0, 0, 0, 0)
        preview_grid.addWidget(self.viewer_stack, 0, 0)
        preview_grid.addWidget(self.preview_controls, 0, 0,
                               alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        self.loading_panel = QFrame()
        self.loading_panel.setObjectName("loadingInfoPanel")
        self.loading_panel.setMinimumWidth(330)
        self.loading_panel.setMaximumWidth(530)
        self.loading_panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.loading_panel.setStyleSheet("QFrame#loadingInfoPanel {background:rgba(248,250,253,242); border:1px solid #c8d9e6; border-radius:6px;} QLabel {font-size:12px;}")
        loading_layout = QVBoxLayout(self.loading_panel)
        loading_layout.setContentsMargins(10, 7, 10, 7)
        loading_layout.setSpacing(4)
        loading_row = QHBoxLayout()
        self.loading_label = _label("", wrap=True)
        self.loading_label.setMinimumWidth(150)
        loading_row.addWidget(self.loading_label, 1)
        self.loading_cancel = QPushButton("取消載入")
        self.loading_cancel.setObjectName("cancelLoadingButton")
        self.loading_cancel.clicked.connect(self._cancel_loading)
        loading_row.addWidget(self.loading_cancel)
        self.loading_retry = QPushButton("重試")
        self.loading_retry.setObjectName("retryLoadingButton")
        self.loading_retry.clicked.connect(lambda: self._loading_retry() if self._loading_retry is not None else None)
        loading_row.addWidget(self.loading_retry)
        loading_layout.addLayout(loading_row)
        self.loading_detail = _label("", "muted", wrap=True)
        self.loading_detail.setMinimumHeight(self.loading_detail.fontMetrics().lineSpacing() * 2 + 4)
        loading_layout.addWidget(self.loading_detail)
        self.loading_progress = QProgressBar()
        self.loading_progress.setRange(0, 0)
        loading_layout.addWidget(self.loading_progress)
        self.loading_panel.hide()
        viewer_layout.addWidget(preview_host, 1)
        self.wardrobe_host = QWidget()
        self.wardrobe_host.setFixedWidth(434)
        wardrobe_layout = QVBoxLayout(self.wardrobe_host)
        wardrobe_layout.setContentsMargins(0, 0, 0, 0)
        wardrobe_layout.setSpacing(0)
        self.wardrobe_panel = WardrobePanel()
        self.wardrobe_panel.outfitChanged.connect(self._outfit_changed)
        self.wardrobe_panel.slotOpened.connect(self.open_wardrobe_slot)
        self.wardrobe_panel.visibilityRequested.connect(self._toggle_wardrobe_slot)
        self.wardrobe_panel.defaultRequested.connect(self._toggle_wardrobe_default)
        self.wardrobe_panel.noneRequested.connect(self._undress_wardrobe)
        self.wardrobe_panel.restoreRequested.connect(self._default_wardrobe)
        self.wardrobe_panel.presetSelected.connect(self._select_outfit_preset)
        self.wardrobe_panel.saveRequested.connect(self.save_outfit_preset)
        self.wardrobe_scroll = QScrollArea()
        self.wardrobe_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.wardrobe_scroll.setWidgetResizable(False)
        self.wardrobe_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.wardrobe_scroll.setMinimumHeight(0)
        self.wardrobe_scroll.setWidget(self.wardrobe_panel)
        wardrobe_layout.addWidget(self.wardrobe_scroll, 1)
        self.side_panel = QStackedWidget()
        self.side_panel.setObjectName("readerSidePanel")
        self.side_panel.setFixedWidth(434)
        self.side_panel.addWidget(self.wardrobe_host)
        self.side_panel.addWidget(self.skill_learning)
        self.side_panel.setCurrentWidget(self.wardrobe_host)
        viewer_layout.addWidget(self.side_panel)
        work.addWidget(viewer_frame, 1)

        transport = QHBoxLayout()
        transport.setSpacing(6)
        self.home_button = self._transport_button(QStyle.StandardPixmap.SP_MediaSkipBackward, "第一幀 · Home", lambda: self.select_frame(0))
        self.previous_button = self._transport_button(QStyle.StandardPixmap.SP_MediaSeekBackward, "上一段起點 · ←", lambda: self.step_key(-1))
        self.play_button = QPushButton("播放")
        self.play_button.setObjectName("playButton")
        self.play_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.play_button.setToolTip("播放 / 暫停 · Space")
        self.play_button.clicked.connect(self.toggle_playback)
        self.next_button = self._transport_button(QStyle.StandardPixmap.SP_MediaSeekForward, "下一段起點 · →", lambda: self.step_key(1))
        self.end_button = self._transport_button(QStyle.StandardPixmap.SP_MediaSkipForward, "最後一幀 · End", lambda: self.select_frame(len(self._frames) - 1))
        for button in (self.home_button, self.previous_button, self.play_button, self.next_button, self.end_button):
            transport.addWidget(button)
        transport.addSpacing(5)
        self.loop_check = _CheckBox("循環")
        self.loop_check.setChecked(True)
        transport.addWidget(self.loop_check)
        self.speed_combo = QComboBox()
        self.speed_combo.setObjectName("speedCombo")
        self.speed_combo.setFixedWidth(88)
        for text, speed in (("0.25×", .25), ("0.5×", .5), ("1×", 1.), ("1.5×", 1.5), ("2×", 2.), ("4×", 4.)):
            self.speed_combo.addItem(text, speed)
        self.speed_combo.setCurrentIndex(2)
        self.speed_combo.setToolTip("只調整預覽速度，不改變來源時長")
        self.speed_combo.currentIndexChanged.connect(self._speed_changed)
        transport.addWidget(self.speed_combo)
        self.copy_character_button = QPushButton("人物加入我的動作")
        self.copy_character_button.setObjectName("copyCharacterActionButton")
        self.copy_character_button.setToolTip("預設加入整段；在時間軸明確選取後加入選中段。保留人物圖層與時間參照，排除技能特效。")
        self.copy_character_button.clicked.connect(self.copy_character_to_local_action)
        transport.addWidget(self.copy_character_button)
        transport.addSpacing(7)
        self.mode_summary = _label("尚未選取資源", "modeSummary")
        self.mode_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        transport.addWidget(self.mode_summary, 1)
        self.time_label = _label("— / — ms", "timeReadout")
        self.time_label.setMinimumWidth(166)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        transport.addWidget(self.time_label)
        work.addLayout(transport)

        editor_row = QHBoxLayout()
        editor_row.setSpacing(6)
        self.edit_mode_label = _label("系統資源 · 唯讀", "sectionTitle")
        editor_row.addWidget(self.edit_mode_label)
        self.duplicate_action_button = QPushButton("備份到我的動作 · Ctrl+D")
        self.duplicate_action_button.setObjectName("duplicateActionButton")
        self.duplicate_action_button.clicked.connect(self.duplicate_current_action)
        editor_row.addWidget(self.duplicate_action_button)
        self.copy_segments_button = QPushButton("複製")
        self.copy_segments_button.setToolTip("複製選中段 · Ctrl+C")
        self.copy_segments_button.clicked.connect(self.copy_selected_segments)
        editor_row.addWidget(self.copy_segments_button)
        self.paste_segments_button = QPushButton("插入")
        self.paste_segments_button.setToolTip("插入到選中段之後 · Ctrl+V")
        self.paste_segments_button.clicked.connect(self.paste_selected_segments)
        editor_row.addWidget(self.paste_segments_button)
        self.delete_segments_button = QPushButton("刪除")
        self.delete_segments_button.setToolTip("刪除選中本機段 · Del")
        self.delete_segments_button.clicked.connect(self.delete_selected_segments)
        editor_row.addWidget(self.delete_segments_button)
        editor_row.addStretch()
        editor_fields = QHBoxLayout()
        editor_fields.setSpacing(6)
        self.edit_status = _label("系統資源保持唯讀；在「我的動作」保存與修改本機版本。", "muted")
        self.edit_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.edit_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        editor_fields.addWidget(self.edit_status, 1)
        editor_fields.addWidget(_label("圖索引", "muted"))
        self.segment_image_index = QSpinBox()
        self.segment_image_index.setObjectName("segmentImageIndex")
        self.segment_image_index.setRange(-1, 999999)
        self.segment_image_index.setSpecialValueText("空段")
        self.segment_image_index.setFixedWidth(90)
        editor_fields.addWidget(self.segment_image_index)
        editor_fields.addWidget(_label("持續 ms", "muted"))
        self.segment_duration = QSpinBox()
        self.segment_duration.setObjectName("segmentDuration")
        self.segment_duration.setRange(0, 86400000)
        self.segment_duration.setFixedWidth(106)
        self.segment_duration.valueChanged.connect(lambda duration: self._remember_pose_insert_duration(duration))
        editor_fields.addWidget(self.segment_duration)
        self.apply_segment_button = QPushButton("套用到選中段")
        self.apply_segment_button.setObjectName("applySegmentButton")
        self.apply_segment_button.clicked.connect(self.apply_segment_changes)
        editor_fields.addWidget(self.apply_segment_button)

        timeline_panel = QFrame()
        timeline_panel.setObjectName("timelinePanel")
        timeline_layout = QVBoxLayout(timeline_panel)
        timeline_layout.setContentsMargins(0, 0, 0, 0)
        timeline_layout.setSpacing(0)
        timeline_header = QHBoxLayout()
        timeline_header.setContentsMargins(12, 7, 12, 6)
        self.timeline_title = _label("時間軸", "sectionTitle")
        timeline_header.addWidget(self.timeline_title)
        timeline_header.addSpacing(11)
        self.frame_readout = _label("尚未選取圖片", "frameReadout")
        self.frame_readout.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        transport.insertWidget(transport.count() - 1, self.frame_readout, 1)
        self.mode_summary.hide()
        transport.removeWidget(self.mode_summary)
        self.edit_mode_label.hide()
        self.duplicate_action_button.setText("備份")
        self.duplicate_action_button.setToolTip("備份系統動作 · Ctrl+D")
        for control in (self.duplicate_action_button, self.copy_segments_button, self.paste_segments_button, self.delete_segments_button):
            timeline_header.addWidget(control)
        timeline_header.addStretch()
        timeline_header.addWidget(_label("圖索引", "muted"))
        self.segment_image_index.setFixedWidth(66)
        timeline_header.addWidget(self.segment_image_index)
        timeline_header.addWidget(_label("持續 ms", "muted"))
        self.segment_duration.setFixedWidth(76)
        timeline_header.addWidget(self.segment_duration)
        self.apply_segment_button.setText("套用")
        timeline_header.addWidget(self.apply_segment_button)
        timeline_header.addWidget(_label("時間縮放", "muted"))
        self.timeline_zoom = QSlider(Qt.Orientation.Horizontal)
        self.timeline_zoom.setObjectName("timelineZoom")
        self.timeline_zoom.setRange(100, 3200)
        self.timeline_zoom.setSingleStep(100)
        self.timeline_zoom.setValue(100)
        self.timeline_zoom.setFixedWidth(90)
        self.timeline_zoom.setToolTip("100% 顯示整段；所有持續時間依同一時間比例縮放")
        timeline_header.addWidget(self.timeline_zoom)
        timeline_layout.addLayout(timeline_header)
        self.timeline = TimelineWidget()
        self.timeline.frameSelected.connect(lambda index: self.select_frame(index, keep_selection=True))
        self.timeline.timeSelected.connect(self.seek_time)
        self.timeline.selectionChanged.connect(self._selection_changed)
        self.timeline.trackVisibilityChanged.connect(self.preview.set_hidden_tracks)
        self.timeline_zoom.valueChanged.connect(self.timeline.set_scale)
        timeline_layout.addWidget(self.timeline)
        work.addWidget(timeline_panel)
        self.edit_status.setToolTip("Space 播放 · ← → 前後段 · Ctrl/Shift 多選 · Ctrl+C 複製 · Ctrl+V 插入 · Del 刪段")
        work.addWidget(self.edit_status)
        work.removeWidget(viewer_frame)
        work.removeWidget(timeline_panel)
        work.removeWidget(self.edit_status)
        work.removeItem(transport)
        transport.setParent(None)
        lower = QWidget()
        lower_layout = QVBoxLayout(lower)
        lower_layout.setContentsMargins(0, 0, 0, 0)
        lower_layout.setSpacing(6)
        lower_layout.addLayout(transport)
        lower_layout.addWidget(timeline_panel, 1)
        lower_layout.addWidget(self.edit_status)
        self.timeline.setMaximumHeight(16777215)
        self.timeline.setMinimumHeight(166)
        self.preview_timeline_splitter = QSplitter(Qt.Orientation.Vertical)
        self.preview_timeline_splitter.setObjectName("previewTimelineSplitter")
        self.preview_timeline_splitter.setHandleWidth(6)
        self.preview_timeline_splitter.setChildrenCollapsible(False)
        self.preview_timeline_splitter.addWidget(viewer_frame)
        self.preview_timeline_splitter.addWidget(lower)
        self.preview_timeline_splitter.setStretchFactor(0, 1)
        self.preview_timeline_splitter.setStretchFactor(1, 0)
        saved = self.settings.value("layout/previewTimelineSplitter")
        if saved:
            self.preview_timeline_splitter.restoreState(saved)
        else:
            self.preview_timeline_splitter.setSizes([560, 300])
        self.preview_timeline_splitter.splitterMoved.connect(lambda *args: self.settings.setValue(
            "layout/previewTimelineSplitter", self.preview_timeline_splitter.saveState()))
        work.addWidget(self.preview_timeline_splitter, 1)
        splitter.addWidget(workspace)
        splitter.setSizes([504, 1040])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self._build_source_dialog()
        self.wardrobe_picker = self.wardrobe_panel.picker
        self.wardrobe_picker.pageRequested.connect(self._request_wardrobe_page)
        self.wardrobe_picker.itemChosen.connect(self._choose_wardrobe_item)
        self.wardrobe_picker.cancelled.connect(self._cancel_visible_wardrobe_page)
        self.wardrobe_panel.set_wardrobe(None)
        self._selection_changed(())

    def _character_id(self) -> str:
        return str(value(self._character, "id", ""))

    def _show_view_controls(self) -> None:
        self.view_controls.adjustSize()
        position = self.view_button.mapToGlobal(self.view_button.rect().bottomRight())
        position.setX(position.x() - self.view_controls.width())
        bounds = self.view_button.screen().availableGeometry()
        position.setX(max(bounds.left(), min(position.x(), bounds.right() - self.view_controls.width() + 1)))
        position.setY(max(bounds.top(), min(position.y(), bounds.bottom() - self.view_controls.height() + 1)))
        self.view_controls.move(position)
        self.view_controls.show()
        # A first native popup show may add the platform's window offset.
        self.view_controls.move(position)

    def show_runtime_settings(self) -> None:
        self.view_controls.hide()
        dialog = getattr(self, "runtime_settings", None)
        if dialog is not None and dialog.isVisible():
            dialog.raise_()
            return
        if dialog is not None:
            dialog.deleteLater()
        dialog = self.runtime_settings = QDialog(self)
        dialog.setObjectName("runtimeSettingsDialog")
        dialog.setWindowTitle("播放與資源設定")
        dialog.resize(500, 450)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        self.show_loading_check = _CheckBox("顯示圖片讀取數量（縮放資訊上方）")
        self.show_loading_check.setChecked(self._show_loading_info)
        layout.addWidget(self.show_loading_check)
        self.auto_play_check = _CheckBox("打開連續動畫時自動播放")
        self.auto_play_check.setChecked(self._auto_play_continuous)
        self.auto_play_check.setToolTip("適用於有順序和時間的來源動畫、錄製、我的動作及已核對的基礎演示。原始姿勢表仍由自己的巡覽開關控制。")
        layout.addWidget(self.auto_play_check)
        layout.addWidget(_label("多個視窗共用", "sectionTitle"))
        self.multiple_instances_check = _CheckBox("允許程式多開")
        self.multiple_instances_check.setToolTip("此設定影響之後啟動的新版視窗；已開啟的視窗會繼續使用。")
        layout.addWidget(self.multiple_instances_check)
        ram_row = QHBoxLayout()
        ram_row.addWidget(_label("所有新版視窗共用記憶體目標"), 1)
        self.shared_ram_spin = QDoubleSpinBox()
        self.shared_ram_spin.setObjectName("sharedRamGiB")
        self.shared_ram_spin.setRange(.5, 128.)
        self.shared_ram_spin.setDecimals(1)
        self.shared_ram_spin.setSingleStep(.5)
        self.shared_ram_spin.setSuffix(" GB")
        ram_row.addWidget(self.shared_ram_spin)
        layout.addLayout(ram_row)
        self.disk_cache_check = _CheckBox("使用磁碟快取，減少保留在記憶體的圖片")
        layout.addWidget(self.disk_cache_check)
        disk_row = QHBoxLayout()
        disk_row.addWidget(_label("磁碟快取上限"), 1)
        self.disk_budget_spin = QDoubleSpinBox()
        self.disk_budget_spin.setRange(1., 1024.)
        self.disk_budget_spin.setDecimals(1)
        self.disk_budget_spin.setSuffix(" GB")
        disk_row.addWidget(self.disk_budget_spin)
        layout.addLayout(disk_row)
        self.runtime_status_label = _label("", "muted", wrap=True)
        layout.addWidget(self.runtime_status_label)
        layout.addWidget(_label("超過目標時會減少快取，並將可重用的圖片暫存到磁碟。正在讀取、繪製的畫面和系統開銷仍需記憶體；目標不是作業系統的硬性上限。", "muted", wrap=True))
        self.runtime_settings_note = _label("", "muted", wrap=True)
        layout.addWidget(self.runtime_settings_note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Apply).setText("套用")
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("關閉")
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self._apply_runtime_settings)
        buttons.rejected.connect(dialog.close)
        layout.addWidget(buttons)
        self._runtime_policy_dirty = set()
        self._refresh_runtime_status(update_controls=True)
        self.multiple_instances_check.toggled.connect(lambda: self._runtime_policy_dirty.add("allow_multiple_instances"))
        self.shared_ram_spin.valueChanged.connect(lambda: self._runtime_policy_dirty.add("budget_bytes"))
        self.disk_cache_check.toggled.connect(lambda: self._runtime_policy_dirty.add("disk_cache_enabled"))
        self.disk_budget_spin.valueChanged.connect(lambda: self._runtime_policy_dirty.add("disk_budget_bytes"))
        timer = QTimer(dialog)
        timer.setInterval(1000)
        timer.timeout.connect(lambda: self._refresh_runtime_status(update_controls=not self._runtime_policy_dirty))
        dialog.finished.connect(timer.stop)
        timer.start()
        dialog.show()

    def _refresh_runtime_status(self, *, update_controls: bool = False) -> None:
        function = getattr(self.service, "runtime_budget_status", None)
        if function is None:
            status = {"budget_bytes": 5 * 1024 ** 3, "allow_multiple_instances": True,
                      "disk_cache_enabled": True, "disk_budget_bytes": 20 * 1024 ** 3}
        else:
            try:
                status = function()
            except (OSError, ValueError, RuntimeError) as exc:
                self.runtime_status_label.setText("共用資源狀態暫時無法讀取：" + str(exc))
                return
        if update_controls:
            controls = (self.shared_ram_spin, self.multiple_instances_check, self.disk_cache_check, self.disk_budget_spin)
            blockers = [QSignalBlocker(control) for control in controls]
            self.shared_ram_spin.setValue(status.get("budget_bytes", 5 * 1024 ** 3) / 1024 ** 3)
            self.multiple_instances_check.setChecked(status.get("allow_multiple_instances", True))
            self.disk_cache_check.setChecked(status.get("disk_cache_enabled", True))
            self.disk_budget_spin.setValue(status.get("disk_budget_bytes", 20 * 1024 ** 3) / 1024 ** 3)
            del blockers
        if function is None:
            self.runtime_status_label.setText("此資料服務未提供共用資源管理。播放與載入顯示設定仍可使用。")
        else:
            memory = status.get("private_bytes", status.get("accounted_bytes", 0)) / 1024 ** 3
            self.runtime_status_label.setText(
                f"已管理 {status.get('tracked_processes', 0)} 個新版視窗 · 記憶體 {memory:.2f} / {status.get('budget_bytes', 0) / 1024 ** 3:.1f} GB\n"
                f"磁碟快取 {status.get('disk_bytes', 0) / 1024 ** 3:.2f} / {status.get('disk_budget_bytes', 0) / 1024 ** 3:.1f} GB"
                + (" · 正在減少快取" if status.get("over_budget") else ""))
        enabled = callable(getattr(self.service, "configure_runtime_budget", None))
        for control in (self.shared_ram_spin, self.multiple_instances_check, self.disk_cache_check, self.disk_budget_spin):
            control.setEnabled(enabled)

    def _apply_runtime_settings(self) -> None:
        if self._runtime_policy_dirty and hasattr(self.service, "configure_runtime_budget"):
            try:
                changes = {}
                if "allow_multiple_instances" in self._runtime_policy_dirty:
                    changes["allow_multiple_instances"] = self.multiple_instances_check.isChecked()
                if "disk_budget_bytes" in self._runtime_policy_dirty:
                    changes["disk_budget_bytes"] = round(self.disk_budget_spin.value() * 1024 ** 3)
                disk_enabled = (self.disk_cache_check.isChecked() if "disk_cache_enabled" in self._runtime_policy_dirty
                                else None)
                budget = (round(self.shared_ram_spin.value() * 1024 ** 3) if "budget_bytes" in self._runtime_policy_dirty
                          else None)
                self.service.configure_runtime_budget(budget, disk_cache_enabled=disk_enabled, **changes)
            except (OSError, ValueError, RuntimeError) as exc:
                self.runtime_settings_note.setText("共用設定未套用：" + str(exc))
                return
        self._show_loading_info = self.show_loading_check.isChecked()
        self._auto_play_continuous = self.auto_play_check.isChecked()
        self.settings.setValue("view/showLoadingInfo", self._show_loading_info)
        self.settings.setValue("playback/autoPlayContinuous", self._auto_play_continuous)
        self._runtime_policy_dirty.clear()
        self._refresh_loading_info()
        self._refresh_runtime_status(update_controls=True)
        self.runtime_settings_note.setText("已套用。多開、記憶體與磁碟設定由新版視窗共用；播放與載入顯示設定已保存。")

    def _poll_runtime_budget(self) -> None:
        if self._closed:
            return
        try:
            if hasattr(self.service, "maintain_skill_cache"):
                self.service.maintain_skill_cache()
            status = self.service.runtime_budget_status()
        except (OSError, ValueError, RuntimeError):
            return
        budget = int(status.get("budget_bytes", 5 * 1024 ** 3))
        processes = max(1, int(status.get("tracked_processes", 1)))
        cache_budget = 0 if status.get("over_budget") else min(40 * 1024 * 1024, budget // processes // 32)
        self.preview.set_cache_budget(cache_budget)
        if not status.get("over_budget"):
            self._schedule_pose_batch()

    def _preview_image_read_error(self, message: str) -> None:
        self._loading_last_message = "預覽圖片讀取失敗：" + message
        self._loading_last_error = True
        self.status_label.setText(self._loading_last_message)
        self._refresh_loading_info()

    def _update_preload_choices(self, characters: tuple[Any, ...]) -> None:
        while self.preload_grid.count():
            entry = self.preload_grid.takeAt(0)
            if entry.widget() is not None:
                entry.widget().deleteLater()
        self._preload_boxes.clear()
        selected = set(value(self._source_preferences, "preload_character_ids", ()))
        for position, character in enumerate(characters):
            character_id = str(value(character, "id", ""))
            box = _CheckBox(str(value(character, "label", character_id)))
            box.setObjectName(f"preloadCharacter_{character_id}")
            box.setChecked(character_id in selected)
            box.toggled.connect(self._preload_selection_changed)
            self._preload_boxes[character_id] = box
            self.preload_grid.addWidget(box, position // 4, position % 4)

    def _save_source_preferences(self) -> None:
        if self._source_preferences is None or self._session_error or not self._wardrobe_writable:
            return
        self._session = self._session.upsert_source(self._source_preferences)
        self._session_dirty = True
        self._autosave_timer.start()

    def _preload_selection_changed(self, *args: Any) -> None:
        if self._source_preferences is None:
            return
        checked = tuple(character_id for character_id, box in self._preload_boxes.items() if box.isChecked())
        self._source_preferences = replace(self._source_preferences, preload_character_ids=checked)
        self._save_source_preferences()
        self._refresh_preload_queue()
        if self._background_worker is not None:
            self._background_worker.cancel()
            self._background_worker = None
        self._start_next_preload()

    def _refresh_preload_queue(self) -> None:
        available = tuple(str(value(character, "id", "")) for character in value(self._snapshot, "characters", ()))
        self._preload_queue = list(wardrobe_states.ordered_preload(self._source_preferences, available)) if self._source_preferences else []
        self._preload_queue = [character_id for character_id in self._preload_queue
                               if character_id not in self._loaded_characters and character_id != self._character_id()]

    def _preview_frame_painted(self) -> None:
        if self._closed or self._first_frame_painted or not self.preview.has_pixels or not self._frames:
            return
        self._first_frame_painted = True
        if self._skill_after_first_frame:
            self._skill_after_first_frame = False
            self._request_skill_catalog()
        self._start_next_preload()

    def _start_next_preload(self) -> None:
        if (self._closed or not self._first_frame_painted or self._background_worker is not None
                or self._character_worker is not None or not hasattr(self.service, "ensure_character")):
            return
        while self._preload_queue:
            character_id = self._preload_queue.pop(0)
            if character_id not in self._loaded_characters:
                break
        else:
            return
        scan_generation = self._scan_generation
        worker = _ReadWorker(lambda progress: self.service.ensure_character(character_id, progress))
        self._background_worker = worker
        worker.signals.result.connect(lambda character: self._preload_character_ready(scan_generation, character))
        worker.signals.finished.connect(lambda: self._preload_finished(worker, scan_generation))
        self._start_worker(worker)

    def _preload_character_ready(self, scan_generation: int, character: Any) -> None:
        if self._closed or scan_generation != self._scan_generation:
            return
        character_id = str(value(character, "id", ""))
        self._loaded_characters[character_id] = character
        for index in range(self.character_combo.count()):
            if value(self.character_combo.itemData(index), "id") == character_id:
                self.character_combo.setItemData(index, character)
                break
        box = self._preload_boxes.get(character_id)
        if box is not None:
            box.setToolTip("角色目錄已就緒；切換時讀取所需姿勢與時裝。")

    def _preload_finished(self, worker: _ReadWorker, scan_generation: int) -> None:
        if self._background_worker is worker:
            self._background_worker = None
            if not self._closed and scan_generation == self._scan_generation:
                self._start_next_preload()

    def _character_ready(self, generation: int, character: Any) -> None:
        if self._closed or generation != self._character_generation or value(character, "id") != self._character_id():
            return
        self._character_worker = None
        self._preload_character_ready(self._scan_generation, character)
        self._character = character
        self._fill_character_jobs()

    def _character_load_error(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._character_generation:
            self._character_worker = None
            self.job_combo.setEnabled(False)
            self.preview.set_message("此角色暫時無法讀取", message)
            self.status_label.setText(message)
            self._start_next_preload()

    def _pose_render_options(self, method: Any, outfit: Any) -> dict[str, Any]:
        apply_outfit = self.pose_browser.apply_outfit_check.isChecked()
        keep_hair = self.pose_browser.keep_hair_check.isChecked()
        if "apply_outfit" in inspect.signature(method).parameters:
            return {"outfit": outfit, "apply_outfit": apply_outfit, "keep_hair": keep_hair}
        # Older local providers can still receive an independent render overlay.
        if not apply_outfit:
            outfit = deepcopy(outfit if outfit is not None else value(self._wardrobe, "default_outfit", {}))
            for slot, choice in outfit.items():
                choice["enabled"] = slot == "skin" or (slot == "hair" and keep_hair)
        return {"outfit": outfit}

    def show_pose_outfit_template(self) -> None:
        if self._wardrobe is None:
            self.edit_status.setText("角色服裝目錄就緒後，可設定原始姿勢的專屬服裝。")
            return
        panel = getattr(self, "pose_template_panel", None)
        if panel is None:
            panel = self.pose_template_panel = PoseOutfitOverlay(self.centralWidget())
            # Keep the old inspection aliases while the selector is now an
            # ordinary child widget rather than a separate top-level dialog.
            self.pose_template_dialog = panel
            self.pose_template_choices = panel.options
            self.pose_template_name = panel.name_edit
            self.pose_template_note = panel.note
            panel.previewsRequested.connect(self._request_pose_option_previews)
            panel.applyRequested.connect(self._apply_pose_template_overlay)
            panel.closed.connect(self._cancel_pose_option_previews)
        self._cancel_pose_option_previews()
        self._populate_pose_outfit_options()
        panel.note.setText("依序為 0 基礎、各職業、已存／自訂搭配；縮圖一律使用原始姿勢 0。")
        self._position_pose_template_overlay()
        panel.show()
        panel.raise_()
        panel.options.setFocus()

    def _populate_pose_outfit_options(self, *, preserve: bool = False) -> None:
        panel = self.pose_template_panel
        source_key = str(value(self._wardrobe, "source_key", ""))
        existing = wardrobe_states.pose_outfit_template(self._session, source_key, self._character_id(),
                                                        str(value(self._job, "id", "")))
        options = []
        snapshots = {}
        self._pose_job_rows = {}
        def add(kind, identity, label, state=None, name="專屬服裝", *, outfit=None, available=True, detail=""):
            key = (kind, identity)
            options.append({"key": key, "label": label, "name": name, "available": available, "detail": detail})
            if available:
                restored = wardrobe_states.restore_character_state(self._wardrobe, state if outfit is None else
                    self._state_from_outfit(self._wardrobe, outfit))
                rendered = deepcopy(wardrobe_states.to_render_outfit(self._wardrobe, restored.state))
                snapshots[key] = self._pose_option_snapshot(rendered)
        choices = self._job_outfit_options or options_for_character(self._wardrobe, tuple(value(self._character, "jobs", ())))
        for index, option in enumerate(choices):
            kind, identity = ("base", "") if index == 0 else ("job", option.id)
            add(kind, identity, f"{index} · {option.label}", name=option.label, outfit=option.outfit,
                available=option.available, detail="\n".join((*option.notes, *option.source_paths)))
            if index > 0 and option.job_id not in self._job_outfit_resolved:
                self._pose_job_rows[(kind, identity)] = option.job_id
        if existing is not None:
            add("existing", "", "自訂 · 保留專屬服裝：" + existing.label, existing.state, existing.label)
        if self._wardrobe_state is not None:
            add("current", "", "自訂 · 採用目前衣櫃 · 獨立保存快照", self._wardrobe_state)
        for preset in self._session.wardrobe_presets:
            if (preset.state.source_key, preset.state.character_id) == (source_key, self._character_id()):
                add("preset", preset.id, "已存搭配：" + preset.label, preset.state, preset.label)
        self._pose_option_rows = snapshots
        panel.set_options(options, existing.label if existing else "專屬服裝", preserve=preserve)

    def _resolve_visible_pose_jobs(self, keys: Any) -> None:
        if self._pose_job_worker is not None or not hasattr(self.service, "job_outfit_options"):
            return
        job_id = next((self._pose_job_rows[tuple(key)] for key in keys if tuple(key) in self._pose_job_rows
                       and self._pose_job_rows[tuple(key)] not in self._job_outfit_resolved), "")
        if not job_id:
            return
        generation, character_id = self._pose_option_generation, self._character_id()
        worker = _ReadWorker(lambda progress: self.service.job_outfit_options(character_id, job_id, progress=progress))
        self._pose_job_worker = worker
        worker.signals.result.connect(lambda options: self._pose_job_options_loaded(generation, job_id, options))
        worker.signals.error.connect(lambda message: self._pose_job_options_error(generation, job_id, message))
        worker.signals.finished.connect(lambda: self._pose_job_options_finished(worker))
        self._start_worker(worker)

    def _pose_job_options_loaded(self, generation: int, job_id: str, options: Any) -> None:
        panel = getattr(self, "pose_template_panel", None)
        if self._closed or generation != self._pose_option_generation or panel is None or not panel.isVisible():
            return
        self._job_outfit_resolved.add(job_id)
        self._job_outfit_options = tuple(options)
        self._populate_pose_outfit_options(preserve=True)
        self._request_pose_option_previews(panel.visible_keys())

    def _pose_job_options_error(self, generation: int, job_id: str, message: str) -> None:
        panel = getattr(self, "pose_template_panel", None)
        if not self._closed and generation == self._pose_option_generation and panel is not None:
            self._job_outfit_resolved.add(job_id)
            panel.note.setToolTip("此職業示範搭配尚未取得：" + message)

    def _pose_job_options_finished(self, worker: _ReadWorker) -> None:
        if self._pose_job_worker is worker:
            self._pose_job_worker = None
        panel = getattr(self, "pose_template_panel", None)
        if not self._closed and panel is not None and panel.isVisible():
            self._resolve_visible_pose_jobs(panel.visible_keys())

    def _pose_option_snapshot(self, outfit: dict[str, Any]) -> dict[str, Any]:
        table_id = self.pose_browser.table_id or next((str(value(table, "id", "")) for table in self._pose_tables
            if int(value(table, "frame_count", 0)) > 0), "")
        context = (self.root_path.text().strip(), str(value(self._wardrobe, "source_key", "")),
                   self._character_id(), str(value(self._job, "id", "")), table_id)
        key = context + (json.dumps(outfit, sort_keys=True, separators=(",", ":")),)
        return {"outfit": deepcopy(outfit), "table_id": table_id, "cache_key": key}

    def _position_pose_template_overlay(self) -> None:
        panel = getattr(self, "pose_template_panel", None)
        root = self.centralWidget()
        if panel is None or root is None:
            return
        anchor = root.mapFromGlobal(self.pose_browser.mapToGlobal(QPoint(self.pose_browser.width(), 0)))
        width = min(480, max(320, root.width() - 16))
        height = min(500, max(350, self.pose_browser.height()), max(260, root.height() - 16))
        left = max(8, min(anchor.x() + 9, root.width() - width - 8))
        top = max(8, min(max(anchor.y(), (root.height() - height) // 2), root.height() - height - 8))
        panel.setGeometry(left, top, width, height)
        if panel.isVisible():
            panel.raise_()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        panel = getattr(self, "pose_template_panel", None)
        if panel is not None and panel.isVisible():
            self._position_pose_template_overlay()
            QTimer.singleShot(0, self._position_pose_template_overlay)

    def _apply_pose_template_overlay(self, key: Any, name: str) -> None:
        key = tuple(key)
        panel = getattr(self, "pose_template_panel", None)
        if panel is None or not panel.isVisible() or key not in self._pose_option_rows:
            return
        if self._save_pose_outfit_template(key[0], key[1], name):
            panel.close()
        else:
            panel.note.setText(self.edit_status.text())

    def _cancel_pose_option_previews(self) -> None:
        self._pose_option_generation += 1
        self._pose_option_rows.clear()
        self._pose_option_visible = ()
        if self._pose_job_worker is not None:
            self._pose_job_worker.cancel()
        for worker in self._pose_option_workers.values():
            worker.cancel()

    def _request_pose_option_previews(self, keys: Any) -> None:
        panel = getattr(self, "pose_template_panel", None)
        if self._closed or panel is None or not panel.isVisible():
            return
        self._resolve_visible_pose_jobs(keys)
        self._pose_option_visible = tuple(tuple(key) for key in keys if tuple(key) in self._pose_option_rows)
        wanted = {self._pose_option_rows[key]["cache_key"] for key in self._pose_option_visible}
        for cache_key, worker in self._pose_option_workers.items():
            if cache_key not in wanted:
                worker.cancel()
        for key in self._pose_option_visible:
            cache_key = self._pose_option_rows[key]["cache_key"]
            cached = self._pose_option_cache.get(cache_key)
            if cached is not None:
                self._pose_option_cache.move_to_end(cache_key)
                panel.set_preview(key, cached[0], cached[1], cached[2])
        self._schedule_pose_option_preview()

    def _schedule_pose_option_preview(self) -> None:
        panel = getattr(self, "pose_template_panel", None)
        if self._closed or panel is None or not panel.isVisible() or self._pose_option_workers:
            return
        choice = next((key for key in self._pose_option_visible
            if self._pose_option_rows[key]["cache_key"] not in self._pose_option_cache), None)
        if choice is None:
            return
        snapshot = deepcopy(self._pose_option_rows[choice])
        generation, character_id = self._pose_option_generation, self._character_id()
        method = getattr(self.service, "pose_thumbnail_batch", None)
        fallback = getattr(self.service, "pose_page", None)
        def read(progress):
            if not snapshot["table_id"] or (method is None and fallback is None):
                raise ValueError("此角色沒有可讀取的原始姿勢 0。")
            if method is not None:
                return method(character_id, snapshot["table_id"], (0,), progress,
                    **self._pose_template_preview_options(method, snapshot["outfit"]))
            page = fallback(character_id, snapshot["table_id"], 0, 1, progress,
                **self._pose_template_preview_options(fallback, snapshot["outfit"]))
            return tuple(value(page, "items", ()))
        worker = _ReadWorker(read)
        cache_key = snapshot["cache_key"]
        self._pose_option_workers[cache_key] = worker
        worker.signals.result.connect(lambda cells: self._pose_option_preview_loaded(generation, cache_key, cells))
        worker.signals.error.connect(lambda message: self._pose_option_preview_failed(generation, cache_key, message))
        worker.signals.finished.connect(lambda: self._pose_option_preview_finished(cache_key, worker))
        self._start_worker(worker, "讀取原始姿勢 0 · 專屬服裝預覽")

    @staticmethod
    def _pose_template_preview_options(method: Any, outfit: Any) -> dict[str, Any]:
        result = {"outfit": deepcopy(outfit)}
        if "apply_outfit" in inspect.signature(method).parameters:
            result.update(apply_outfit=True, keep_hair=False)
        return result

    def _pose_option_preview_loaded(self, generation: int, cache_key: Any, cells: Any) -> None:
        panel = getattr(self, "pose_template_panel", None)
        if (self._closed or panel is None or not panel.isVisible() or generation != self._pose_option_generation
                or not any(row["cache_key"] == cache_key for row in self._pose_option_rows.values())):
            return
        rows = tuple(cells)
        if len(rows) != 1 or value(rows[0], "image_index") != 0:
            self._pose_option_preview_failed(generation, cache_key, "未取得原始姿勢索引 0，沒有改用目前姿勢或其他索引。")
            return
        cell = rows[0]
        try:
            pixmap = _image_to_pixmap(value(cell, "thumbnail"))
        except (OSError, ValueError, RuntimeError) as exc:
            self._pose_option_preview_failed(generation, cache_key, str(exc))
            return
        if pixmap.width() > 96 or pixmap.height() > 96:
            pixmap = pixmap.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
        status = "ready" if not pixmap.isNull() else ("empty" if value(cell, "status") == "empty" else "unavailable")
        tooltip = "\n".join(("目前角色 · 原始姿勢索引 0", *map(str, value(cell, "notes", ())), *map(str, value(cell, "source_paths", ()))))
        self._pose_option_cache[cache_key] = (pixmap, tooltip, status)
        self._pose_option_cache.move_to_end(cache_key)
        while len(self._pose_option_cache) > 12:
            old_key, _old = self._pose_option_cache.popitem(last=False)
            for key, row in self._pose_option_rows.items():
                if row["cache_key"] == old_key:
                    panel.clear_preview(key)
        for key in self._pose_option_visible:
            if self._pose_option_rows[key]["cache_key"] == cache_key:
                panel.set_preview(key, pixmap, tooltip, status)

    def _pose_option_preview_failed(self, generation: int, cache_key: Any, message: str) -> None:
        if generation != self._pose_option_generation or self._closed:
            return
        self._pose_option_cache[cache_key] = (QPixmap(), "原始姿勢索引 0：" + message, "unavailable")
        while len(self._pose_option_cache) > 12:
            old_key, _old = self._pose_option_cache.popitem(last=False)
            panel = getattr(self, "pose_template_panel", None)
            if panel is not None:
                for key, row in self._pose_option_rows.items():
                    if row["cache_key"] == old_key:
                        panel.clear_preview(key)
        panel = getattr(self, "pose_template_panel", None)
        if panel is not None and panel.isVisible():
            for key in self._pose_option_visible:
                if self._pose_option_rows[key]["cache_key"] == cache_key:
                    panel.set_preview(key, QPixmap(), "原始姿勢索引 0：" + message, "unavailable")

    def _pose_option_preview_finished(self, cache_key: Any, worker: _ReadWorker) -> None:
        if self._pose_option_workers.get(cache_key) is worker:
            self._pose_option_workers.pop(cache_key, None)
        self._schedule_pose_option_preview()

    def _refresh_pose_template_current_preview(self) -> None:
        panel = getattr(self, "pose_template_panel", None)
        key = ("current", "")
        if panel is None or not panel.isVisible() or key not in self._pose_option_rows or self._wardrobe_state is None:
            return
        restored = wardrobe_states.restore_character_state(self._wardrobe, self._wardrobe_state)
        outfit = wardrobe_states.to_render_outfit(self._wardrobe, restored.state)
        snapshot = self._pose_option_snapshot(outfit)
        if snapshot["cache_key"] != self._pose_option_rows[key]["cache_key"]:
            self._pose_option_rows[key] = snapshot
            panel.clear_preview(key)
            self._request_pose_option_previews(panel.visible_keys())

    def _save_pose_outfit_template(self, kind: str, preset_id: str = "", label: str = "專屬服裝") -> bool:
        if self._wardrobe is None:
            return False
        source_key = str(value(self._wardrobe, "source_key", ""))
        job_id = str(value(self._job, "id", ""))
        template = None
        if kind == "existing":
            existing = wardrobe_states.pose_outfit_template(self._session, source_key, self._character_id(), job_id)
            if existing is None:
                return False
            template = replace(existing, label=label)
        elif kind == "current" and self._wardrobe_state is not None:
            template = wardrobe_states.PoseOutfitTemplate(job_id, label, deepcopy(self._wardrobe_state))
        elif kind == "preset":
            preset = next((item for item in self._session.wardrobe_presets if item.id == preset_id
                and (item.state.source_key, item.state.character_id) == (source_key, self._character_id())), None)
            if preset is None:
                self.edit_status.setText("這個已存搭配不屬於目前角色與來源，未套用。")
                return False
            template = wardrobe_states.PoseOutfitTemplate(job_id, label or preset.label, deepcopy(preset.state))
        elif kind == "base":
            template = wardrobe_states.PoseOutfitTemplate(job_id, label, wardrobe_states.new_character_state(self._wardrobe))
        elif kind == "job":
            option = next((row for row in self._job_outfit_options if row.id == preset_id and row.available), None)
            if option is None or option.outfit is None:
                self.edit_status.setText("此職業搭配尚無可核對的來源，未套用。")
                return False
            template = wardrobe_states.PoseOutfitTemplate(job_id, label, self._state_from_outfit(self._wardrobe, option.outfit))
        else:
            return False
        updated = (self._session.upsert_pose_template(template) if template is not None else
                   self._session.remove_pose_template(source_key, self._character_id(), job_id))
        if self._session_error:
            self.edit_status.setText(self._session_error)
            return False
        try:
            self.session_store.save(updated)
        except (ValueError, OSError) as exc:
            self.edit_status.setText("專屬服裝未儲存：" + str(exc))
            return False
        self._session, self._session_dirty = updated, False
        self._autosave_timer.stop()
        previous_outfit = deepcopy(self._pose_outfit)
        self._set_pose_outfit_snapshot(template)
        if previous_outfit == self._pose_outfit:
            self.edit_status.setText("專屬服裝名稱已保存；外觀未變，保留已讀取的縮圖。")
            return True
        self._pose_template_generation += 1
        if not self._request_effective_pose_table():
            self._reset_pose_preload()
            if self.pose_browser.table_id:
                self._request_pose_page(self.pose_browser.table_id, self.pose_browser.page)
            if self._source_kind == "slice":
                self.show_selected_slice()
        self.edit_status.setText("原始姿勢已使用" + (template.label if template else "可用基礎搭配") + "；右側衣櫃保持獨立。")
        return True

    def _set_pose_outfit_snapshot(self, template: Any = None) -> None:
        if self._wardrobe is None:
            self._pose_outfit, self._pose_template_label = {}, ""
        else:
            restored = wardrobe_states.restore_character_state(self._wardrobe, template.state if template is not None else
                self._state_from_outfit(self._wardrobe, self._current_job_outfit()))
            self._pose_outfit = deepcopy(wardrobe_states.to_render_outfit(self._wardrobe, restored.state))
            self._pose_template_label = template.label if template is not None else str(value(self._job_default_option, "label", "可用基礎搭配（未核實官方轉職預設）"))
            if restored.missing_sources:
                self._pose_template_label += " · 部分來源缺少"
        self.pose_browser.set_template_caption(self._pose_template_label)

    def _pose_options_changed(self) -> None:
        self._pose_template_generation += 1
        self._reset_pose_preload()
        if self._source_kind == "slice":
            self.show_selected_slice()
        if self.pose_browser.table_id:
            self._request_pose_page(self.pose_browser.table_id, self.pose_browser.page)

    def _pose_selection_changed(self, table_id: str, selected: Any) -> None:
        if hasattr(self, "copy_segments_button"):
            self.copy_segments_button.setEnabled(bool(selected))
            self.paste_segments_button.setEnabled(self._local_action is not None or self._slice_target is not None)
        if selected and hasattr(self, "edit_status"):
            self.edit_status.setText(f"已選 {len(selected)} 個原始姿勢 · Ctrl+C 複製，Ctrl+V 插入目前的我的動作選取之後。")

    def _copy_pose_selection(self) -> None:
        indices = self.pose_browser.selected_indices
        table_id = self.pose_browser.table_id
        if not indices:
            self.edit_status.setText("先在原始姿勢中選取要複製的姿勢；Ctrl 多選、Shift 連選。")
            return
        table = next((table for table in self._pose_tables if str(value(table, "id", "")) == table_id), None)
        source_ref = projects.SourceClipRef(self._character_id(), str(value(self._job, "id", "body")), table_id)
        duration = self._pose_insert_duration_ms
        segments = tuple(projects.ActionSegment(
            "segment:" + uuid4().hex, index, duration, table_id, source_ref,
            index, index, None, "unknown_native", "image_slice", "user", index, "source",
            (index,), (None,), (None,), (None,), tuple(value(table, "source_paths", ()))) for index in indices)
        clipboard = projects.SegmentClipboard(self._character_id(), segments, "原始姿勢選取")
        QApplication.clipboard().setText(projects.clipboard_to_json(clipboard))
        self._clipboard = clipboard
        self.edit_status.setText(f"已複製 {len(indices)} 個原始姿勢 · 本機自訂 {duration} ms，來源時長仍未知。")

    def _remember_pose_insert_duration(self, duration: int) -> None:
        if self._local_action is not None:
            self._pose_insert_duration_ms = duration

    def _pose_table_browse_changed(self, table_id: str) -> None:
        self._stop_pose_preview()
        self._reset_pose_preload()
        if self._source_kind == "slice" and self._load_worker is not None:
            self._load_generation += 1
            self._load_worker.cancel()

    def _stop_pose_preview(self) -> None:
        self._pose_browsing = False
        self._pose_browse_timer.stop()
        self.pose_browser.stop_autoplay()

    def _pose_autoplay_changed(self, enabled: bool) -> None:
        self._pose_browsing = enabled
        self._pose_browse_timer.stop()
        if not enabled:
            if self._source_kind == "slice" and self._load_worker is not None:
                self._load_generation += 1
                self._load_worker.cancel()
            return
        self._remember_skill_view()
        self.pause()
        if not self.preview.has_manual_view:
            self.preview.freeze_view()
            self._pose_frozen_table_id = self.pose_browser.table_id
        self._pose_browse_index = self.pose_browser.selected_index
        self._next_pose_preview()

    def _next_pose_preview(self) -> None:
        total = self.pose_browser.total_items
        if self._closed or not self._pose_browsing or not total:
            self._stop_pose_preview()
            return
        self._pose_browse_index = (self._pose_browse_index + 1) % total
        self._gallery_pose_selected(self.pose_browser.table_id, self._pose_browse_index)

    def _pose_preview_error(self, generation: int, image_index: int, message: str) -> None:
        if self._closed or generation != self._load_generation:
            return
        self.mode_summary.setText(f"姿勢 IMG #{image_index} · 此索引無法顯示")
        self.mode_summary.setToolTip(message)
        self.preview.set_message(f"原始姿勢 IMG #{image_index}", "此索引無法顯示；來源索引仍保留。")
        self._frames = ()
        self._clip = None
        self._sync_active_skill_clips()
        self._total_ms = 0
        self.timeline.set_clip((), preview_only=True)
        self._set_transport_enabled(False)
        self.pose_browser.set_selected(self.pose_browser.table_id, image_index)
        if self._pose_browsing:
            self._pose_browse_timer.start()

    def _image_counts(self) -> dict[str, int]:
        return {str(value(table, "id")): int(value(table, "frame_count", 0)) for table in self._pose_tables}

    def _toggle_wardrobe(self, expanded: bool) -> None:
        if expanded:
            with QSignalBlocker(self.skill_button):
                self.skill_button.setChecked(False)
            self.side_panel.setCurrentWidget(self.wardrobe_host)
            self.side_panel.show()
        elif not self.skill_button.isChecked():
            self.side_panel.hide()
        self.wardrobe_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.LeftArrow)
        if expanded and self._wardrobe_state is not None:
            self._queue_wardrobe_save()
            if not self.wardrobe_picker.slot_id:
                self.open_wardrobe_slot("coat")
        elif not expanded:
            self._cancel_wardrobe_page()

    def _preview_camera_changed(self, scale: float) -> None:
        self._pose_frozen_table_id = None
        found = self.zoom_combo.findData(scale)
        with QSignalBlocker(self.zoom_combo):
            if found < 0:
                found = next((index for index in range(self.zoom_combo.count())
                              if self.zoom_combo.itemText(index).startswith("手動")), -1)
                if found < 0:
                    self.zoom_combo.addItem("手動視野", scale)
                    found = self.zoom_combo.count() - 1
                self.zoom_combo.setItemData(found, scale)
                self.zoom_combo.setItemText(found, f"手動 {scale * 100:g}%")
            self.zoom_combo.setCurrentIndex(found)
        self.zoom_combo.setToolTip(f"目前 {scale * 100:g}% · 適合視窗會重設縮放和平移")

    def _reset_pixel_view(self) -> None:
        with QSignalBlocker(self.zoom_combo):
            self.zoom_combo.setCurrentIndex(self.zoom_combo.findData(1.))
        self._set_preview_zoom(1.)

    def _set_preview_zoom(self, factor: float | None) -> None:
        self._pose_frozen_table_id = None
        self.preview.set_zoom(factor)

    @staticmethod
    def _state_from_outfit(wardrobe: Any, outfit: Any) -> Any:
        state = wardrobe_states.new_character_state(wardrobe)
        slots = dict(state.slots)
        for slot_id, choice in dict(outfit or {}).items():
            if slot_id in slots:
                slots[slot_id] = wardrobe_states.SlotState(bool(value(choice, "enabled", False)), value(choice, "item_id"))
        return replace(state, slots=slots)

    @staticmethod
    def _wardrobe_mode_key(wardrobe: Any) -> str:
        return json.dumps((str(value(wardrobe, "source_key", "")), str(value(wardrobe, "character_id", ""))),
                          ensure_ascii=False, separators=(",", ":"))

    def _mark_wardrobe_mode(self, automatic: bool) -> None:
        if self._wardrobe is not None:
            self._wardrobe_modes[self._wardrobe_mode_key(self._wardrobe)] = {
                "automatic": automatic, "job_id": str(value(self._job, "id", "")),
                "outfit": wardrobe_states.to_outfit(self._wardrobe_state) if self._wardrobe_state is not None else {}}
            self.settings.setValue("wardrobe/selectionModes", json.dumps(self._wardrobe_modes, ensure_ascii=False))

    @staticmethod
    def _restore_job_wardrobe(wardrobe: Any, saved: Any, default: Any, mode: Any, presets: Any = ()) -> Any:
        restored = wardrobe_states.restore_character_state(wardrobe, saved)
        if saved is None:
            automatic = True
        elif isinstance(mode, dict) and isinstance(mode.get("automatic"), bool):
            automatic = mode["automatic"] and ("outfit" not in mode or mode["outfit"] == wardrobe_states.to_outfit(saved))
        else:
            # Older versions saved automatic base previews as ordinary state.
            # A saved outfit or any explicit/prior/visibility change is retained.
            matches_preset = any((value(preset.state, "source_key"), value(preset.state, "character_id")) ==
                (wardrobe.source_key, wardrobe.character_id)
                and wardrobe_states.to_outfit(preset.state) == wardrobe_states.to_outfit(saved) for preset in presets)
            automatic = (not matches_preset and all(slot.default_active and not slot.has_previous for slot in saved.slots.values())
                         and wardrobe_states.to_outfit(saved) == wardrobe_states.to_outfit(wardrobe_states.new_character_state(wardrobe)))
        if automatic and restored.writable:
            state = MainWindow._state_from_outfit(wardrobe, value(default, "outfit", None) or wardrobe.default_outfit)
            if saved is not None:
                # A default may retain an explicit prior choice for the next
                # right double click, even when its job default changes.
                state = replace(state, slots={slot_id: replace(restored.state.slots.get(slot_id, target),
                    enabled=target.enabled, item_id=target.item_id, default_active=True)
                    for slot_id, target in state.slots.items()})
            restored = wardrobe_states.restore_character_state(wardrobe, state)
        return restored, automatic

    def _load_character_resources(self) -> None:
        if getattr(self, "pose_template_dialog", None) is not None:
            self.pose_template_dialog.close()
        self._cancel_wardrobe_page()
        self._stop_pose_preview()
        self._reset_pose_preload()
        self._skin_generation += 1
        if self._skin_worker is not None:
            self._skin_worker.cancel()
            self._skin_worker = None
        self._slice_target = None
        self.local_name.clear()
        self.wardrobe_panel.reset_preset_name()
        self._catalog_generation += 1
        self._wardrobe_page_generation += 1
        self._thumbnail_generation += 1
        self._pose_page_generation += 1
        generation = self._catalog_generation
        character_id = self._character_id()
        job_id = str(value(self._job, "id", ""))
        basic_demos_allowed = bool(value(self._job, "basic_demos_allowed", True))
        self._pose_tables = ()
        self._wardrobe = None
        self._wardrobe_state = None
        self._job_default_option = None
        self._job_outfit_options = ()
        self._job_outfit_resolved.clear()
        self._outfit = deepcopy(self._outfits_by_character.get(character_id, {}))
        self.wardrobe_panel.set_wardrobe(None)
        self.wardrobe_picker.set_slots(())
        self.wardrobe_picker.set_busy()
        self.pose_browser.set_tables(())
        with QSignalBlocker(self.pose_table_combo), QSignalBlocker(self.basic_action_list):
            self.pose_table_combo.clear()
            self.basic_action_list.clear()
        self.slice_index.setRange(0, 0)
        self.slice_preview_button.setEnabled(False)
        self._refresh_my_actions()
        self._refresh_outfit_presets()
        if not character_id:
            return

        saved_states = tuple(self._session.characters)
        saved_templates = tuple(self._session.pose_templates)
        saved_presets = tuple(self._session.wardrobe_presets)
        wardrobe_modes = deepcopy(self._wardrobe_modes)
        jobs = tuple(value(self._character, "jobs", ()))
        use_quick_pose = hasattr(self.service, "ensure_character")
        def read(progress: Callable[..., None]) -> Any:
            progress("正在讀取身體切片與時裝目錄…")
            wardrobe = self.service.wardrobe(character_id) if hasattr(self.service, "wardrobe") else None
            tables = tuple(self.service.pose_library(character_id)) if hasattr(self.service, "pose_library") else ()
            basic = tuple(self.service.basic_actions(character_id, job_id)) if hasattr(self.service, "basic_actions") else ()
            if not basic_demos_allowed:
                basic = tuple(action for action in basic if str(value(action, "kind", "")) != "基礎動作演示")
            quick = None
            effective = None
            effective_error = ""
            job_options = ()
            default = None
            if wardrobe is not None:
                if hasattr(self.service, "job_outfit_options"):
                    job_options = tuple(self.service.job_outfit_options(character_id, job_id, progress=progress))
                else:
                    job_options = options_for_character(wardrobe, jobs)
                default = default_for_job(wardrobe, jobs, job_id, references=job_options)
            saved = next((state for state in saved_states if state.character_id == character_id
                          and state.source_key == str(value(wardrobe, "source_key", ""))), None)
            restored, automatic = self._restore_job_wardrobe(wardrobe, saved, default,
                wardrobe_modes.get(self._wardrobe_mode_key(wardrobe)), saved_presets) if wardrobe is not None else (None, False)
            outfit = wardrobe_states.to_render_outfit(wardrobe, restored.state) if restored is not None else None
            template = next((item for item in saved_templates if item.job_id == job_id
                and item.state.character_id == character_id
                and item.state.source_key == str(value(wardrobe, "source_key", ""))), None)
            pose_restored = wardrobe_states.restore_character_state(wardrobe, template.state if template is not None else
                self._state_from_outfit(wardrobe, value(default, "outfit", None))) if wardrobe is not None else None
            pose_outfit = wardrobe_states.to_render_outfit(wardrobe, pose_restored.state) if pose_restored is not None else None
            if hasattr(self.service, "effective_pose_table") and value(wardrobe, "slots", ()):
                try:
                    effective = self.service.effective_pose_table(character_id, pose_outfit, progress)
                except _Cancelled:
                    raise
                except Exception as exc:
                    effective_error = str(exc)
            if use_quick_pose and basic_demos_allowed and tables and hasattr(self.service, "load_pose"):
                progress("正在準備第一張角色畫面…")
                options = {"outfit": pose_outfit}
                if "apply_outfit" in inspect.signature(self.service.load_pose).parameters:
                    options.update(apply_outfit=True, keep_hair=False)
                from .body_demos import DEMOS
                initial_table = effective or next((table for table in tables if int(value(table, "frame_count", 0)) > 0), tables[0])
                initial_index = 0
                for table in tables:
                    basename = ntpath.basename(str(value(table, "entry_name", "")).replace("/", "\\")).casefold()
                    demo = next((demo for demo in DEMOS.values() if demo.entry_basename.casefold() == basename
                                 and demo.frame_count == int(value(table, "frame_count", 0))), None)
                    if demo is not None and (effective is None or value(table, "id") == value(effective, "id")):
                        initial_table, initial_index = table, demo.idle[0]
                        break
                try:
                    quick = self.service.load_pose(character_id, str(value(initial_table, "id")), initial_index, progress, **options)
                except _Cancelled:
                    raise
                except (ValueError, OSError, KeyError):
                    # An empty index remains inspectable. A basic demo may be available.
                    pass
            return wardrobe, tables, basic, quick, effective, effective_error, template, default, job_options, restored, automatic

        worker = _ReadWorker(read)
        worker.signals.result.connect(lambda result: self._character_resources_loaded(generation, result))
        worker.signals.error.connect(lambda message: self._character_resources_error(generation, message))
        self._start_worker(worker)

    def _character_resources_error(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._catalog_generation:
            self.wardrobe_panel.summary.setText("時裝與切片目錄讀取失敗")
            self.edit_status.setText(message)

    def _character_resources_loaded(self, generation: int, result: Any) -> None:
        if self._closed or generation != self._catalog_generation:
            return
        wardrobe, tables, basic = result[:3]
        quick = result[3] if len(result) > 3 else None
        effective = result[4] if len(result) > 4 else None
        effective_error = result[5] if len(result) > 5 else ""
        basic = tuple(basic) + tuple(action for action in value(self._job, "actions", ())
                                    if str(value(action, "kind", "")) == "來源動作")
        self._wardrobe, self._pose_tables = wardrobe, tuple(tables)
        self._job_default_option = result[7] if len(result) > 7 else None
        self._job_outfit_options = tuple(result[8]) if len(result) > 8 else options_for_character(
            wardrobe, tuple(value(self._character, "jobs", ()))) if wardrobe is not None else ()
        self._job_outfit_resolved = {str(value(self._job, "id", ""))}
        self.wardrobe_panel.set_wardrobe(wardrobe)
        if wardrobe is not None:
            source_key = str(value(wardrobe, "source_key", ""))
            saved = next((state for state in self._session.characters
                          if state.character_id == self._character_id() and state.source_key == source_key), None)
            restored = result[9] if len(result) > 9 else wardrobe_states.restore_character_state(wardrobe, saved)
            self._wardrobe_state, self._wardrobe_writable = restored.state, restored.writable
            self._wardrobe_missing = tuple(restored.missing_sources)
            self.wardrobe_panel.set_state(restored.state, restored.missing_sources)
            self._outfit = wardrobe_states.to_render_outfit(wardrobe, restored.state)
            if len(result) > 10:
                self._mark_wardrobe_mode(bool(result[10]))
            self.wardrobe_panel.default_button.setToolTip("目前職業預設：" + str(value(self._job_default_option, "label", "可用基礎預覽"))
                + "\n" + "\n".join(map(str, value(self._job_default_option, "notes", ()))))
            self._queue_wardrobe_save()
        else:
            self._outfit = {}
        self.wardrobe_picker.set_slots(value(wardrobe, "slots", ()))
        self._configure_wardrobe_for_clip()
        self._outfits_by_character[self._character_id()] = deepcopy(self._outfit)
        template = result[6] if len(result) > 6 else wardrobe_states.pose_outfit_template(self._session,
            str(value(wardrobe, "source_key", "")), self._character_id(), str(value(self._job, "id", "")))
        self._set_pose_outfit_snapshot(template)
        self._save_source_preferences()
        self._refresh_outfit_presets()
        self._set_pose_catalog(tables, effective, 0)
        self._effective_skin_key = (self._character_id(), str(value(self._job, "id", "")), value(self._pose_outfit.get("skin"), "item_id"))
        if effective_error:
            self.edit_status.setText(effective_error)
        if quick is not None:
            quick_table = str(value(quick, "body_sheet_id", ""))
            quick_frames = tuple(value(quick, "frames", ()))
            quick_index = int(value(quick_frames[0], "image_index", 0) or 0) if quick_frames else 0
            for index in range(self.pose_table_combo.count()):
                if value(self.pose_table_combo.itemData(index), "id") == quick_table:
                    with QSignalBlocker(self.pose_table_combo):
                        self.pose_table_combo.setCurrentIndex(index)
                    break
            with QSignalBlocker(self.slice_index):
                self.slice_index.setValue(quick_index)
            self._source_ref = projects.SourceClipRef(self._character_id(), str(value(self._job, "id", "body")),
                                                     quick_table)
            self._source_kind = "slice"
            self._slice_loaded(self._load_generation, quick)
        if quick is not None:
            self.pose_browser.select_table(quick_table)
            self.pose_browser.set_selected(quick_table, quick_index)
        self._request_wardrobe_thumbnails()
        if hasattr(self.service, "ensure_character") and self.wardrobe_toggle.isChecked() and value(wardrobe, "slots", ()):
            QTimer.singleShot(0, lambda: self.open_wardrobe_slot("coat" if "coat" in self._wardrobe_state.slots else next(iter(self._wardrobe_state.slots))))
        with QSignalBlocker(self.basic_action_list):
            self.basic_action_list.clear()
            for action in basic:
                changed = bool(value(action, "basic_changed", False))
                label = ("變更 · " if changed else "") + str(value(action, "label", "基礎動作"))
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, action)
                item.setToolTip("\n".join((str(value(action, "detail", "")), *map(str, value(action, "change_evidence", ())))))
                if not value(action, "available", True):
                    item.setForeground(QColor("#93a1af"))
                self.basic_action_list.addItem(item)
                if changed:
                    item.setBackground(QColor("#fff0c7"))
                    indicator = QLabel(label)
                    indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    indicator.setMinimumWidth(0)
                    indicator.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    indicator.setStyleSheet("background:#fff0c7;color:#925717;border:1px solid #e0b25b;border-radius:4px;padding:4px 7px;")
                    indicator.setToolTip(item.toolTip())
                    item.setSizeHint(QSize(0, 29))
                    self.basic_action_list.setItemWidget(item, indicator)
        self._filter_actions()
        self._selection_changed(self.timeline.selected_segment_indices)
        # A real base action takes priority over the old all-images table.
        preview_action = str(value(self._job, "preview_action_id", ""))
        if self._clip is None and not value(self._job, "basic_demos_allowed", True) and preview_action:
            self._request_clip(preview_action, str(value(self._job, "label", "來源狀態")))
        elif self._clip is None and self._local_action is None and basic:
            first = next((i for i, action in enumerate(basic) if value(action, "available", True)), -1)
            if first >= 0:
                self.resource_tabs.setCurrentIndex(0)
                self.basic_action_list.setCurrentRow(first)

    def _set_pose_catalog(self, tables: Any, effective: Any = None, image_index: int = 0) -> None:
        if effective is not None and not any(value(table, "id") == value(effective, "id") for table in self._pose_tables):
            self._pose_tables += (effective,)
        shown = (effective,) if effective is not None else tuple(tables)
        with QSignalBlocker(self.pose_table_combo):
            self.pose_table_combo.clear()
            for table in shown:
                self.pose_table_combo.addItem(str(value(table, "label", "身體圖片表")), table)
                self.pose_table_combo.setItemData(self.pose_table_combo.count() - 1,
                    "\n".join(str(path) for path in value(table, "source_paths", ())), Qt.ItemDataRole.ToolTipRole)
        self.pose_table_combo.setEnabled(effective is None)
        self.pose_browser.table_combo.setEnabled(effective is None)
        hint = "原始姿勢來源表 · 跟隨專屬服裝的皮膚選擇，與右側衣櫃獨立" if effective is not None else "目前來源沒有有效皮膚對應，可選擇可讀來源表。"
        self.pose_table_combo.setToolTip(hint)
        self.pose_browser.table_combo.setToolTip(hint)
        self.pose_browser.set_tables(shown)
        self._pose_table_changed(self.pose_table_combo.currentIndex())
        count = int(value(shown[0], "frame_count", 0)) if shown else 0
        with QSignalBlocker(self.slice_index):
            self.slice_index.setRange(0, max(0, count - 1, image_index))
            self.slice_index.setValue(image_index)
        if shown:
            self.pose_browser.set_selected(str(value(shown[0], "id", "")), image_index)

    def _request_effective_pose_table(self) -> bool:
        if not hasattr(self.service, "effective_pose_table") or not value(self._wardrobe, "slots", ()):
            return False
        key = self._character_id(), str(value(self._job, "id", "")), value(self._pose_outfit.get("skin"), "item_id")
        if key == self._effective_skin_key:
            return False
        self._stop_pose_preview()
        self._effective_skin_key = key
        self._skin_generation += 1
        generation = self._skin_generation
        catalog_generation = self._catalog_generation
        if self._skin_worker is not None:
            self._skin_worker.cancel()
        self._reset_pose_preload()
        if self._source_kind == "slice":
            self._load_generation += 1
            if self._load_worker is not None:
                self._load_worker.cancel()
        image_index = self.slice_index.value()
        character_id, outfit = self._character_id(), deepcopy(self._pose_outfit)
        worker = _ReadWorker(lambda progress: self.service.effective_pose_table(character_id, outfit, progress))
        self._skin_worker = worker
        worker.signals.result.connect(lambda table: self._effective_pose_table_loaded(generation, catalog_generation, image_index, table))
        worker.signals.error.connect(lambda message: self._effective_pose_table_error(generation, catalog_generation, message))
        self._start_worker(worker)
        return True

    def _effective_pose_table_loaded(self, generation: int, catalog_generation: int, image_index: int, table: Any) -> None:
        if self._closed or generation != self._skin_generation or catalog_generation != self._catalog_generation:
            return
        self._skin_worker = None
        self._set_pose_catalog(self._pose_tables, table, image_index)
        if self._source_kind == "slice":
            self.show_selected_slice()

    def _effective_pose_table_error(self, generation: int, catalog_generation: int, message: str) -> None:
        if not self._closed and generation == self._skin_generation and catalog_generation == self._catalog_generation:
            self._skin_worker = None
            self.pose_browser.set_error(message)
            if self._source_kind == "slice":
                self.preview.set_message("此專屬服裝的來源表暫時無法讀取", message)
            self.edit_status.setText(message)

    def _request_pose_page(self, table_id: str, page: int) -> None:
        if not self._character_id() or not (hasattr(self.service, "pose_thumbnail_batch") or hasattr(self.service, "pose_page")):
            self.pose_browser.set_error("目前資料服務未提供原始姿勢頁面。")
            return
        total = next((int(value(table, "frame_count", 0)) for table in self._pose_tables
                      if str(value(table, "id", "")) == table_id), self.pose_browser.total_items)
        if table_id != self._pose_preload_table:
            self._reset_pose_preload()
            self._pose_preload_table = str(table_id)
            self._pose_preload_total = max(0, total)
            self._pose_preload_target = self._pose_preload_total
        pages = (self._pose_preload_total + self.pose_browser.PAGE_SIZE - 1) // self.pose_browser.PAGE_SIZE
        self._pose_requested_page = max(0, min(int(page), max(0, pages - 1)))
        self._pose_preload_blocked = False
        self._render_pose_page()
        self._schedule_pose_batch()

    def _reset_pose_preload(self) -> None:
        self._pose_page_generation += 1
        if self._pose_page_worker is not None:
            self._pose_page_worker.cancel()
        self._pose_page_worker = None
        self._pose_thumb_cache.clear()
        self._pose_thumb_bytes = 0
        self._pose_seen_indices.clear()
        self._pose_preload_table = ""
        self._pose_preload_total = self._pose_preload_target = 0
        self._pose_requested_page = 0
        self._pose_preload_blocked = False

    def _pose_visible_indices(self) -> tuple[int, ...]:
        start = self._pose_requested_page * self.pose_browser.PAGE_SIZE
        return tuple(range(start, min(self._pose_preload_total, start + self.pose_browser.PAGE_SIZE)))

    def _render_pose_page(self) -> None:
        if not self._pose_preload_table or self.pose_browser.table_id != self._pose_preload_table:
            return
        from .contracts import ThumbnailCell, ThumbnailPage
        cells = []
        for index in self._pose_visible_indices():
            cell = self._pose_thumb_cache.get(index)
            if cell is not None:
                self._pose_thumb_cache.move_to_end(index)
            else:
                cell = ThumbnailCell(str(index), str(index), status="pending", image_index=index,
                                     notes=("等待讀取原始姿勢",))
            cells.append(cell)
        total = self._pose_preload_total
        page = ThumbnailPage(tuple(cells), self._pose_requested_page, self.pose_browser.PAGE_SIZE, total,
                             (total + 3) // 4, (total + self.pose_browser.PAGE_SIZE - 1) // self.pose_browser.PAGE_SIZE)
        self.pose_browser.set_page(page)

    @staticmethod
    def _pose_cell_bytes(cell: Any) -> int:
        image = value(cell, "thumbnail")
        if image is None:
            return 0
        if hasattr(image, "width") and hasattr(image, "height"):
            width = image.width() if callable(image.width) else image.width
            height = image.height() if callable(image.height) else image.height
            return max(0, int(width) * int(height) * 4)
        return len(image) if isinstance(image, (bytes, bytearray, memoryview)) else 0

    def _pose_cache_limit(self) -> int:
        function = getattr(self.service, "runtime_budget_status", None)
        try:
            status = function() if function is not None else {}
        except (OSError, ValueError, RuntimeError):
            status = {}
        return min(32 * 1024 * 1024, int(status.get("budget_bytes", 5 * 1024 ** 3)) //
                   max(1, int(status.get("tracked_processes", 1))) // 64)

    def _schedule_pose_batch(self) -> None:
        if (self._closed or self._pose_page_worker is not None or self._pose_preload_blocked
                or not self._pose_preload_table or not self._pose_preload_total):
            return
        visible = self._pose_visible_indices()
        pending_visible = [index for index in visible if index not in self._pose_thumb_cache]
        pending = pending_visible or [index for index in range(self._pose_preload_target)
                                      if index not in self._pose_seen_indices]
        if not pending:
            return
        status_function = getattr(self.service, "runtime_budget_status", None)
        if status_function is not None and not pending_visible:
            try:
                if status_function().get("over_budget"):
                    self.pose_browser.page_label.setToolTip("背景預載已暫停，等候共用記憶體空間。")
                    return
            except (OSError, ValueError, RuntimeError):
                return
        indices = tuple(pending[:8])
        generation, table_id = self._pose_page_generation, self._pose_preload_table
        character_id, outfit = self._character_id(), deepcopy(self._pose_outfit) or None
        method = getattr(self.service, "pose_thumbnail_batch", None)
        page_method = getattr(self.service, "pose_page", None)
        options = self._pose_render_options(method or page_method, outfit)
        completed, target = len(self._pose_seen_indices), self._pose_preload_target
        legacy_page = indices[0] // self.pose_browser.PAGE_SIZE
        def read(progress):
            progress(f"讀取圖片：{completed}/{max(1, target)}")
            def checked_progress(*parts, **kwargs):
                # A cancelled batch cannot publish its next cell. Keep this
                # aggregate counter separate from nested decoder stage numbers.
                message = " · ".join(str(part) for part in parts)
                prepared = re.search(r"已準備姿勢縮圖 IMG\s+\d+\s*·\s*(\d+)\s*/\s*(\d+)", message)
                if prepared:
                    progress(f"讀取圖片：{min(target, completed + int(prepared[1]))}/{max(1, target)}")
                else:
                    progress()
            if method is not None:
                return method(character_id, table_id, indices, checked_progress, **options)
            legacy = page_method(character_id, table_id, legacy_page, self.pose_browser.PAGE_SIZE,
                                 checked_progress, **options)
            return tuple(value(legacy, "items", ()))
        worker = _ReadWorker(read)
        self._pose_page_worker = worker
        worker.signals.result.connect(lambda cells: self._pose_batch_loaded(generation, table_id, cells))
        worker.signals.error.connect(lambda message: self._pose_page_error(generation, message))
        worker.signals.finished.connect(lambda: self._pose_batch_finished(worker, generation))
        self._start_worker(worker, f"讀取圖片：{completed}/{max(1, target)}",
            lambda: self._request_pose_page(table_id, self._pose_requested_page))

    def _pose_batch_loaded(self, generation: int, table_id: str, cells: Any) -> None:
        if self._closed or generation != self._pose_page_generation or table_id != self._pose_preload_table:
            return
        for cell in tuple(cells):
            index = value(cell, "image_index")
            if not isinstance(index, int) or not 0 <= index < self._pose_preload_total:
                continue
            old = self._pose_thumb_cache.pop(index, None)
            if old is not None:
                self._pose_thumb_bytes -= self._pose_cell_bytes(old)
            self._pose_thumb_cache[index] = cell
            self._pose_thumb_bytes += self._pose_cell_bytes(cell)
            self._pose_seen_indices.add(index)
        keep = set(self._pose_visible_indices())
        limit = self._pose_cache_limit()
        for index in list(self._pose_thumb_cache):
            if self._pose_thumb_bytes <= limit:
                break
            if index not in keep:
                self._pose_thumb_bytes -= self._pose_cell_bytes(self._pose_thumb_cache.pop(index))
        self._render_pose_page()
        if self._pose_page_worker is not None:
            self._worker_loading_progress(id(self._pose_page_worker),
                f"讀取圖片：{min(len(self._pose_seen_indices), self._pose_preload_target)}/{self._pose_preload_target}")

    def _pose_batch_finished(self, worker: _ReadWorker, generation: int) -> None:
        if self._pose_page_worker is worker:
            self._pose_page_worker = None
            if not self._closed and generation == self._pose_page_generation:
                self._schedule_pose_batch()

    def _pose_page_loaded(self, generation: int, table_id: str, page: Any) -> None:
        if not self._closed and generation == self._pose_page_generation and self.pose_browser.table_id == table_id:
            self.pose_browser.set_page(page)

    def _pose_page_error(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._pose_page_generation:
            self._pose_preload_blocked = True
            self.pose_browser.page_label.setToolTip("背景姿勢讀取已暫停：" + message)
            self.edit_status.setText("背景姿勢讀取已暫停；已顯示圖片保留，可在資料來源重試。")
            self.edit_status.setToolTip(message)

    def _gallery_pose_selected(self, table_id: str, image_index: int) -> None:
        self._pose_browse_index = image_index
        if table_id == self._pose_preload_table:
            self._schedule_pose_batch()
        if self._pose_browsing and image_index // self.pose_browser.PAGE_SIZE != self.pose_browser.page:
            self._request_pose_page(table_id, image_index // self.pose_browser.PAGE_SIZE)
        for index in range(self.pose_table_combo.count()):
            if value(self.pose_table_combo.itemData(index), "id") == table_id:
                with QSignalBlocker(self.pose_table_combo), QSignalBlocker(self.slice_index):
                    self.pose_table_combo.setCurrentIndex(index)
                    table = self.pose_table_combo.itemData(index)
                    self.slice_index.setRange(0, max(0, int(value(table, "frame_count", 0)) - 1, image_index))
                    self.slice_index.setValue(image_index)
                self.show_selected_slice()
                self.pose_browser.set_selected(table_id, image_index)
                return

    def _apply_wardrobe_state(self, state: Any, *, render: bool = True, thumbnails: bool = True) -> None:
        self._wardrobe_state = state
        self.wardrobe_panel.set_state(state, self._wardrobe_missing)
        outfit_function = getattr(wardrobe_states, "to_render_outfit", None)
        self._outfit = (outfit_function(self._wardrobe, state) if outfit_function is not None else wardrobe_states.to_outfit(state))
        self._queue_wardrobe_save()
        if thumbnails:
            self._request_wardrobe_thumbnails()
        if render:
            self._outfit_changed(self._outfit)

    def _queue_wardrobe_save(self) -> None:
        if self._wardrobe_state is None:
            return
        if self._session_error or not self._wardrobe_writable:
            self.wardrobe_panel.save_status.setText("保留已存狀態，本次預覽不覆寫")
            self.wardrobe_panel.save_status.setToolTip(self._session_error or "\n".join(self._wardrobe_missing))
            return
        self._session = self._session.upsert_character(self._wardrobe_state)
        self._session_dirty = True
        self.wardrobe_panel.save_status.setText("正在自動保存…")
        self._autosave_timer.start()

    def _flush_wardrobe_state(self) -> None:
        self._autosave_timer.stop()
        if not self._session_dirty or self._session_error:
            return
        try:
            self.session_store.save(self._session)
            self._session_dirty = False
            self.wardrobe_panel.save_status.setText("目前搭配與還原狀態已自動保存")
            self.wardrobe_panel.save_status.setToolTip("")
        except (ValueError, OSError) as exc:
            self._session_error = str(exc)
            self.wardrobe_panel.save_status.setText("未保存，原有狀態保留")
            self.wardrobe_panel.save_status.setToolTip(str(exc))
            self.edit_status.setText(str(exc))

    def _choose_wardrobe_item(self, slot_id: str, item_id: Any) -> None:
        if self._wardrobe_state is None or slot_id not in self._wardrobe_state.slots:
            return
        try:
            self._mark_wardrobe_mode(False)
            state = wardrobe_states.select_item(self._wardrobe_state, slot_id, item_id)
            restored = wardrobe_states.restore_character_state(self._wardrobe, state)
            self._wardrobe_writable = restored.writable
            self._wardrobe_missing = tuple(restored.missing_sources)
            self._apply_wardrobe_state(restored.state)
            self.wardrobe_picker.set_selected(item_id)
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def _toggle_wardrobe_slot(self, slot_id: str) -> None:
        if self._wardrobe_state is not None and slot_id in self._wardrobe_state.slots:
            self._mark_wardrobe_mode(False)
            self._apply_wardrobe_state(wardrobe_states.toggle_visible(self._wardrobe_state, slot_id), thumbnails=False)

    def _toggle_wardrobe_default(self, slot_id: str) -> None:
        if self._wardrobe_state is not None and slot_id in self._wardrobe_state.slots:
            self._mark_wardrobe_mode(False)
            default = self._current_job_outfit().get(slot_id, {"enabled": False, "item_id": None})
            state = self._wardrobe_state
            slot = state.slots[slot_id]
            if slot.default_active and (slot.enabled, slot.item_id) != (default["enabled"], default["item_id"]):
                state = replace(state, slots={**state.slots, slot_id: replace(slot, default_active=False)})
            self._apply_wardrobe_state(wardrobe_states.toggle_default(state, slot_id, default))

    def _undress_wardrobe(self) -> None:
        if self._wardrobe_state is None:
            return
        self._mark_wardrobe_mode(False)
        state = self._wardrobe_state
        for slot_id, slot in state.slots.items():
            if slot.enabled != (slot_id == "skin"):
                state = wardrobe_states.toggle_visible(state, slot_id)
        self._apply_wardrobe_state(state, thumbnails=False)

    def _default_wardrobe(self) -> None:
        if self._wardrobe_state is None:
            return
        state = self._wardrobe_state
        defaults = self._current_job_outfit()
        for slot_id, slot in state.slots.items():
            default = defaults.get(slot_id, {"enabled": False, "item_id": None})
            if not slot.default_active or (slot.enabled, slot.item_id) != (default["enabled"], default["item_id"]):
                if slot.default_active:
                    state = replace(state, slots={**state.slots, slot_id: replace(slot, default_active=False)})
                state = wardrobe_states.toggle_default(state, slot_id, default)
        self._apply_wardrobe_state(state)
        self._mark_wardrobe_mode(True)

    def _current_job_outfit(self) -> dict[str, Any]:
        return deepcopy(value(self._job_default_option, "outfit", None) or value(self._wardrobe, "default_outfit", {}))

    def _request_wardrobe_thumbnails(self) -> None:
        if self._wardrobe_state is None or not hasattr(self.service, "wardrobe_thumbnails"):
            return
        self._thumbnail_generation += 1
        generation = self._thumbnail_generation
        character_id = self._character_id()
        selections = wardrobe_states.to_outfit(self._wardrobe_state)
        worker = _ReadWorker(lambda progress: self.service.wardrobe_thumbnails(character_id, selections, progress))
        worker.signals.result.connect(lambda result: self._wardrobe_thumbnails_loaded(generation, result))
        worker.signals.error.connect(lambda message: self._wardrobe_thumbnail_error(generation, message))
        self._start_worker(worker)

    def _wardrobe_thumbnails_loaded(self, generation: int, result: Any) -> None:
        if not self._closed and generation == self._thumbnail_generation:
            self.wardrobe_panel.set_thumbnails(result)

    def _wardrobe_thumbnail_error(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._thumbnail_generation:
            self.wardrobe_panel.summary.setToolTip(message)

    def open_wardrobe_slot(self, slot_id: str) -> None:
        if self._wardrobe_state is None or slot_id not in self._wardrobe_state.slots:
            return
        self.wardrobe_panel.flush_pending_clicks()
        self.wardrobe_toggle.setChecked(True)
        choice = self._wardrobe_state.slots[slot_id]
        self.wardrobe_picker.open_slot(slot_id, choice.item_id)
        self._queue_wardrobe_save()
        self._request_wardrobe_page(slot_id, -1)

    def _request_wardrobe_page(self, slot_id: str, page: int) -> None:
        if self._wardrobe_state is None or not hasattr(self.service, "wardrobe_page"):
            self.wardrobe_picker.set_error("目前資料服務未提供時裝頁面。")
            return
        self._cancel_wardrobe_page()
        self._wardrobe_page_generation += 1
        generation = self._wardrobe_page_generation
        character_id = self._character_id()
        choice = self._wardrobe_state.slots.get(slot_id)
        item_id = value(choice, "item_id")
        saved_page = int(value(choice, "browse_page", 0))
        self.wardrobe_picker.set_busy()
        def read(progress: Callable[..., None]) -> Any:
            requested_page = page
            if requested_page < 0:
                requested_page = saved_page
                if item_id is not None:
                    try:
                        options = ({"page_size": self.wardrobe_picker.PAGE_SIZE}
                                   if "page_size" in inspect.signature(self.service.wardrobe_item_location).parameters else {})
                        requested_page, _cell = self.service.wardrobe_item_location(character_id, slot_id, item_id, progress, **options)
                    except (ValueError, KeyError):
                        pass
            return self.service.wardrobe_page(character_id, slot_id, requested_page, self.wardrobe_picker.PAGE_SIZE, progress)
        worker = _ReadWorker(read)
        self._wardrobe_page_worker = worker
        worker.signals.progress.connect(lambda message: self._wardrobe_page_progress(generation, message))
        worker.signals.result.connect(lambda result: self._wardrobe_page_loaded(generation, slot_id, result))
        worker.signals.error.connect(lambda message: self._wardrobe_page_error(generation, message))
        self._start_worker(worker)

    def _cancel_wardrobe_page(self, result: int = 0) -> None:
        self._wardrobe_page_generation += 1
        if self._wardrobe_page_worker is not None:
            self._wardrobe_page_worker.cancel()
            self._wardrobe_page_worker = None

    def _cancel_visible_wardrobe_page(self) -> None:
        self._cancel_wardrobe_page()
        self.wardrobe_picker.set_error("已取消讀取；再次選擇部位即可重試。")
        self.wardrobe_picker.status_label.setText("讀取已取消 · 可重新選擇部位")

    def _wardrobe_page_progress(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._wardrobe_page_generation:
            self.wardrobe_picker.status_label.setText("首次整理同款配色…")
            self.wardrobe_picker.status_label.setToolTip(message)

    def _wardrobe_page_loaded(self, generation: int, slot_id: str, page: Any) -> None:
        if self._closed or generation != self._wardrobe_page_generation or self._wardrobe_state is None:
            return
        if self.wardrobe_picker.slot_id != slot_id:
            return
        choice = self._wardrobe_state.slots.get(slot_id)
        self.wardrobe_picker.set_page(page, value(choice, "item_id"))
        if choice is not None:
            self._apply_wardrobe_state(wardrobe_states.set_browse(self._wardrobe_state, slot_id,
                int(value(page, "page", 0))), render=False, thumbnails=False)

    def _wardrobe_page_error(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._wardrobe_page_generation:
            self.wardrobe_picker.set_error(message)

    def _basic_action_changed(self, current: QListWidgetItem | None, previous: QListWidgetItem | None = None) -> None:
        if current is not None:
            with QSignalBlocker(self.action_list), QSignalBlocker(self.my_action_list):
                self.action_list.setCurrentRow(-1)
                self.my_action_list.setCurrentRow(-1)
            self._source_kind = "basic"
            self._action_changed(current, previous)

    @staticmethod
    def _action_text(action: Any) -> str:
        label = str(value(action, "label", value(action, "id", "技能")))
        status = PLAYBACK_LABELS.get(str(value(action, "playback_status", "")), "")
        return f"{label} · {status}" if status else label

    def _default_skill_icon(self) -> QIcon:
        icon = getattr(self, "_skill_fallback_icon", None)
        if icon is None:
            pixmap = QPixmap(28, 28)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#789bb6"))
            painter.drawRoundedRect(1, 1, 26, 26, 5, 5)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "技")
            painter.end()
            icon = self._skill_fallback_icon = QIcon(pixmap)
        return icon

    @staticmethod
    def _metadata_only_action(action: Any) -> bool:
        return str(value(action, "playback_status", "")) == "metadata_only" or (
            str(value(action, "kind", "")) == "公開技能" and not value(action, "available", True)
            and int(value(action, "source_count", 0)) == 0)

    def _metadata_visibility_changed(self, visible: bool) -> None:
        self._show_metadata_skills = visible
        self.settings.setValue("view/showMetadataSkills", visible)
        self._filter_actions()
        if self._skill_learning_model is not None:
            self.skill_learning.set_catalog(self._skill_learning_model, show_metadata=visible)

    def show_skill_learning(self) -> None:
        self.skill_learning.set_identity(str(value(self._character, "label", "")), str(value(self._job, "label", "")))
        if self._skill_learning_model is None and self._skill_worker is None:
            self._request_skill_catalog()
        with QSignalBlocker(self.skill_button), QSignalBlocker(self.wardrobe_toggle):
            self.skill_button.setChecked(True)
            self.wardrobe_toggle.setChecked(False)
        self._cancel_wardrobe_page()
        self.side_panel.setCurrentWidget(self.skill_learning)
        self.side_panel.show()

    def _close_skill_learning(self) -> None:
        with QSignalBlocker(self.skill_button):
            self.skill_button.setChecked(False)
        if hasattr(self, "side_panel"):
            self.side_panel.setVisible(self.wardrobe_toggle.isChecked())
            self.side_panel.setCurrentWidget(self.wardrobe_host)

    def _cancel_local_icon_index(self, *args) -> None:
        self._icon_index_generation += 1
        if self._icon_index_worker is not None:
            self._icon_index_worker.cancel()
            self._icon_index_worker = None

    def show_local_icon_index(self) -> None:
        self._cancel_local_icon_index()
        generation = self._icon_index_generation
        reader = getattr(self.service, "local_skill_icon_atlases", None)
        self.local_icon_index.reset()
        self.local_icon_index.show()
        if reader is None or not self._character_id():
            self.local_icon_index.set_error("目前來源尚未提供可核對的本機圖示表。")
            return
        character_id = self._character_id()
        worker = _ReadWorker(lambda progress: reader(character_id, progress))
        self._icon_index_worker = worker
        worker.signals.result.connect(lambda tables: self.local_icon_index.set_atlases(tables)
            if not self._closed and generation == self._icon_index_generation and character_id == self._character_id() else None)
        worker.signals.error.connect(lambda message: self.local_icon_index.set_error(message)
            if not self._closed and generation == self._icon_index_generation and character_id == self._character_id() else None)
        self._start_worker(worker)

    def _request_local_icon_page(self, atlas_id: str, page: int) -> None:
        self._cancel_local_icon_index()
        generation = self._icon_index_generation
        reader = getattr(self.service, "local_skill_icon_page", None)
        if reader is None:
            self.local_icon_index.set_error("目前來源尚未提供圖示表分頁。")
            return
        character_id = self._character_id()
        self.local_icon_index.set_busy()
        worker = _ReadWorker(lambda progress: reader(character_id, atlas_id, page, self.local_icon_index.PAGE_SIZE, progress))
        self._icon_index_worker = worker
        worker.signals.result.connect(lambda result: self.local_icon_index.set_page(result)
            if not self._closed and generation == self._icon_index_generation and character_id == self._character_id() else None)
        worker.signals.error.connect(lambda message: self.local_icon_index.set_error(message)
            if not self._closed and generation == self._icon_index_generation and character_id == self._character_id() else None)
        self._start_worker(worker)

    def _learning_skill_selected(self, action_id: str) -> None:
        for index in range(self.action_list.count()):
            item = self.action_list.item(index)
            if str(value(item.data(Qt.ItemDataRole.UserRole), "id", "")) == action_id:
                if self.action_list.currentRow() == index:
                    self._action_changed(item)
                else:
                    self.action_list.setCurrentRow(index)
                return

    def _request_skill_catalog(self) -> None:
        self._skill_generation += 1
        generation = self._skill_generation
        if not hasattr(self.service, "skill_actions") or self._character is None or self._job is None:
            return
        character_id, job_id = self._character_id(), str(value(self._job, "id", ""))
        self.skill_learning.set_busy()
        def read(progress: Callable[..., None]) -> Any:
            actions = self.service.skill_actions(character_id, job_id, progress, verify=True)
            model_reader = getattr(self.service, "skill_tree", None)
            model = model_reader(character_id, job_id, progress, verify=True) if model_reader is not None else None
            if model is not None:
                nodes = []
                icon_reader = getattr(self.service, "skill_icon", None)
                for source_node in value(model, "nodes", ()):
                    node = dict(source_node) if isinstance(source_node, dict) else dict(vars(source_node))
                    action_id = str(value(source_node, "id", value(source_node, "action_id", "")))
                    node["action_id"] = action_id
                    node["icon_status"] = "圖示讀取中；本機來源與既有快取核對中"
                    node["icon_kind"] = str(value(value(source_node, "icon_ref"), "source_kind", ""))
                    nodes.append(node)

                def learning_model() -> Any:
                    return {"nodes": tuple(dict(node) for node in nodes), "groups": tuple(value(model, "groups", ())),
                            "layout_source": str(value(model, "layout_source", "")),
                            "source_paths": tuple(value(model, "source_paths", ())),
                            "native_layout_verified": bool(value(model, "native_layout_verified", False)),
                            "notes": tuple(value(model, "notes", ()))}

                worker.signals.partial.emit({"actions": actions, "learning": learning_model()})
                prepare_icons = getattr(self.service, "prepare_skill_icons", None)
                if prepare_icons is not None:
                    action_ids = tuple(node["action_id"] for node in nodes if node["action_id"])
                    for offset in range(0, len(action_ids), 128):
                        progress("讀取本機技能圖示來源…")
                        try:
                            options = {"allow_network": False} if "allow_network" in inspect.signature(prepare_icons).parameters else {}
                            prepare_icons(character_id, action_ids[offset:offset + 128], progress, **options)
                        except _Cancelled:
                            raise
                        except Exception as exc:
                            LOGGER.info("Skill icon metadata unavailable: %s", exc)
                for position, node in enumerate(nodes):
                    progress("核對本機圖示與既有快取…")
                    action_id = node["action_id"]
                    if icon_reader is not None:
                        try:
                            options = {"allow_network": False} if "allow_network" in inspect.signature(icon_reader).parameters else {}
                            cell = icon_reader(character_id, action_id, progress, **options)
                            icon_kind = str(value(cell, "icon_kind", ""))
                            sourced = value(node, "icon_ref") or icon_kind in ("wiki_reference_icon", "local_script_icon") or "native_icon" in icon_kind
                            node["icon"] = value(cell, "thumbnail") if sourced and value(cell, "status") == "ok" else None
                            node["icon_kind"] = icon_kind
                            node["icon_status"] = str(value(cell, "status", "unavailable"))
                            node["icon_notes"] = tuple(value(cell, "notes", ()))
                            node["icon_source_paths"] = tuple(value(cell, "source_paths", ()))
                        except _Cancelled:
                            raise
                        except Exception as exc:
                            node.update(icon=None, icon_status="unavailable", icon_notes=(str(exc),))
                    if position % 4 == 3 or position == len(nodes) - 1:
                        worker.signals.partial.emit({"actions": actions, "learning": learning_model()})
                model = learning_model()
            return {"actions": actions, "learning": model}
        worker = _ReadWorker(read)
        self._skill_worker = worker
        worker.signals.partial.connect(lambda actions: self._skill_catalog_loaded(generation, actions))
        worker.signals.result.connect(lambda actions: self._skill_catalog_loaded(generation, actions))
        worker.signals.error.connect(lambda message: self._skill_catalog_error(generation, message))
        worker.signals.finished.connect(lambda: self._skill_worker_finished(worker))
        self._start_worker(worker)

    def _skill_worker_finished(self, worker: _ReadWorker) -> None:
        if self._skill_worker is worker:
            self._skill_worker = None

    def _skill_catalog_loaded(self, generation: int, actions: Any) -> None:
        if self._closed or generation != self._skill_generation:
            return
        model = actions.get("learning") if isinstance(actions, dict) else None
        actions = actions["actions"] if isinstance(actions, dict) else actions
        previous = self.action_list.currentItem()
        selected_id = value(previous.data(Qt.ItemDataRole.UserRole), "id") if previous is not None else None
        skills = tuple(action for action in actions if str(value(action, "kind", "")) != "基礎動作演示"
                       and "圖片" not in str(value(action, "kind", "")))
        with QSignalBlocker(self.action_list):
            self.action_list.clear()
            for action in skills:
                item = QListWidgetItem(self._action_text(action))
                item.setIcon(self._default_skill_icon())
                item.setData(Qt.ItemDataRole.UserRole, action)
                status = PLAYBACK_LABELS.get(str(value(action, "playback_status", "")), "未核實")
                item.setToolTip(status + "\n" + str(value(action, "detail", "")))
                if not value(action, "available", True):
                    item.setForeground(QColor("#8999a8"))
                self.action_list.addItem(item)
                if value(action, "id") == selected_id:
                    self.action_list.setCurrentItem(item)
        self.actions_heading.setText(f"技能 · {len(skills)}")
        self._skill_learning_model = model or {"nodes": tuple({
            "action_id": str(value(action, "id", "")), "label": str(value(action, "label", "")),
            "detail": str(value(action, "detail", "")), "playback_status": str(value(action, "playback_status", "")),
            "icon_status": "技能圖示來源尚未提供", "required_level": None,
        } for action in skills), "status": "目前來源未提供已核實的技能圖示與位置",
            "notes": ("沒有以通用圖示替代官方技能圖示；此處僅顯示可讀技能來源。",)}
        self.skill_learning.set_identity(str(value(self._character, "label", "")), str(value(self._job, "label", "")))
        self.skill_learning.set_catalog(self._skill_learning_model, show_metadata=self._show_metadata_skills)
        self._filter_actions()

    def _skill_catalog_error(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._skill_generation:
            self.action_list.setToolTip("技能來源核對未完成：" + message)
            self.skill_learning.set_error("技能來源無法載入：" + message)

    def _pose_table_changed(self, index: int) -> None:
        table = self.pose_table_combo.itemData(index) if index >= 0 else None
        count = int(value(table, "frame_count", 0))
        with QSignalBlocker(self.slice_index):
            self.slice_index.setRange(0, max(0, count - 1))
        self.slice_preview_button.setEnabled(count > 0)
        self.slice_info.setText(f"{count:,} 張真實身體圖 · IMG #0–{max(0, count - 1)}" if count else "此角色沒有已核實的身體圖片表")
        self.slice_insert_button.setEnabled((self._local_action is not None or self._slice_target is not None) and count > 0)
        if table is not None:
            self.pose_browser.select_table(str(value(table, "id", "")))

    def _slice_index_changed(self, index: int) -> None:
        if self._source_kind == "slice":
            self.show_selected_slice()

    def show_selected_slice(self) -> None:
        self.slice_index.interpretText()
        table = self.pose_table_combo.currentData()
        if table is None or not hasattr(self.service, "load_pose"):
            return
        character_id, table_id = self._character_id(), str(value(table, "id"))
        image_index = self.slice_index.value()
        self._remember_skill_view()
        self.pause()
        self._load_generation += 1
        generation = self._load_generation
        if self._load_worker:
            self._load_worker.cancel()
        if not 0 <= image_index < int(value(table, "frame_count", 0)):
            self._pose_preview_error(self._load_generation, image_index,
                f"所選皮膚只有 {value(table, 'frame_count', 0)} 個索引，沒有索引 {image_index}；未替換成其他索引。")
            self.edit_status.setText(self.mode_summary.toolTip())
            return
        if self._local_action is not None:
            self._slice_target = (self._local_action, self.timeline.selected_segment_indices)
        with QSignalBlocker(self.my_action_list), QSignalBlocker(self.basic_action_list), QSignalBlocker(self.action_list):
            self.my_action_list.setCurrentRow(-1)
            self.basic_action_list.setCurrentRow(-1)
            self.action_list.setCurrentRow(-1)
        self._local_action = None
        self._source_kind = "slice"
        self._source_ref = projects.SourceClipRef(character_id, str(value(self._job, "id", "body")), table_id)
        outfit = deepcopy(self._pose_outfit) or None
        options = self._pose_render_options(self.service.load_pose, outfit)
        worker = _ReadWorker(lambda progress: self.service.load_pose(character_id, table_id, image_index, progress, **options))
        self._load_worker = worker
        worker.signals.result.connect(lambda clip: self._slice_loaded(generation, clip))
        worker.signals.error.connect(lambda message: self._pose_preview_error(generation, image_index, message))
        self._start_worker(worker)
        self.mode_summary.setText(f"姿勢自動巡覽 · 正在讀取 IMG #{image_index}…" if self._pose_browsing else f"正在讀取切片 IMG #{image_index}…")

    def _slice_loaded(self, generation: int, clip: Any) -> None:
        if self._closed or generation != self._load_generation:
            return
        self.set_clip(clip, source_ref=self._source_ref)
        self._source_kind = "slice"
        self.play_button.setEnabled(False)
        self.mode_badge.setText("單張切片 · 選圖")
        self.mode_summary.setText("姿勢自動巡覽 · 索引預覽，來源時長未知" if self._pose_browsing else "全部原始姿勢 · 單張索引檢視")
        self.timeline_title.setText("選中切片")
        if self._frames and value(self._frames[0], "image_index") is not None:
            self.pose_browser.set_selected(str(value(clip, "body_sheet_id", "")), int(value(self._frames[0], "image_index")))
        self.edit_status.setText("單張切片只供選圖。建立「我的動作」後可加入切片並自訂持續時間。")
        if self._slice_target is not None:
            self.edit_status.setText(f"選圖加入「{self._slice_target[0].label}」；按「加入我的動作」會插入到先前選中段之後。")
        if self._pose_browsing:
            self.mode_badge.setText("姿勢自動巡覽")
            self._pose_browse_timer.start()

    def _outfit_changed(self, outfit: Any) -> None:
        self._outfit = deepcopy(dict(outfit))
        self._outfits_by_character[self._character_id()] = deepcopy(self._outfit)
        self._refresh_pose_template_current_preview()
        if self._local_action is not None and any(value(segment, "render_mode") == "source_samples" for segment in self._local_action.segments):
            action = projects.with_character_outfit(self._local_action, self._outfit)
            if not self._persist_library(self._library.upsert_action(action)):
                return
            self._local_action = action
            self._source_ref = action.source_ref
        if self._source_kind == "slice" or self._uses_fixed_skill_outfit():
            return
        self._reload_outfit_clip()

    def _reload_outfit_clip(self) -> None:
        if self._uses_fixed_skill_outfit():
            return
        if self._local_action is not None:
            self._request_local_action(self._local_action, self.timeline.selected_segment_indices, preserve_playback=True)
        elif self._source_kind == "slice":
            self.show_selected_slice()
        elif (value(self._clip, "sequence_source") == "client_replay"
              and value(self._clip, "can_override_outfit", False)
              and hasattr(self.service, "apply_recording_outfit")):
            self._request_recording_outfit()
        elif self._loaded_action_id and self._character is not None and self._job is not None:
            self._request_clip(self._loaded_action_id, str(value(self._clip, "label", "動作")),
                               source_kind=self._source_kind, preserve_playback=True)

    def _request_recording_outfit(self) -> None:
        self._load_generation += 1
        generation = self._load_generation
        if self._load_worker is not None:
            self._load_worker.cancel()
        character_id, clip, outfit = self._character_id(), self._clip, deepcopy(self._outfit)
        worker = _ReadWorker(lambda progress: self.service.apply_recording_outfit(character_id, clip, outfit, progress))
        self._load_worker = worker
        worker.signals.result.connect(lambda rendered: self._recording_outfit_loaded(generation, rendered))
        worker.signals.error.connect(lambda message: self._recording_outfit_error(generation, message))
        self._start_worker(worker, "套用時裝 · 保留當前播放狀態", self._reload_outfit_clip)

    def _recording_outfit_loaded(self, generation: int, clip: Any) -> None:
        if self._closed or generation != self._load_generation:
            return
        playback_view = self._capture_playback_view()
        reference = self._source_ref
        self.set_clip(clip, source_ref=reference)
        self._restore_playback_view(playback_view)

    def _capture_playback_view(self) -> dict[str, Any]:
        camera = self.preview._camera_center
        return {"position": self._position_ms, "sample": self._frame_index, "playing": self._playing,
                "zoom": self.timeline_zoom.value(), "scroll": self.timeline.horizontalScrollBar().value(),
                "selected": self.timeline.selected_segment_indices, "explicit": self.timeline.has_explicit_selection,
                "anchor": self.timeline._selection_anchor, "vertical_scroll": self.timeline.verticalScrollBar().value(),
                "hidden_tracks": self.timeline.hidden_tracks, "collapsed_groups": tuple(sorted(self.timeline._collapsed_groups)),
                "clothes": self.clothes_check.isChecked(), "effects": self.effects_check.isChecked(),
                "scene": self.scene_check.isChecked(), "speed": self.speed_combo.currentData(),
                "loop": self.loop_check.isChecked(), "preview_zoom": self.preview._zoom,
                "camera": (camera.x(), camera.y()) if camera is not None else None,
                "checker": self.checker_check.isChecked(), "origin": self.origin_check.isChecked()}

    def _restore_playback_view(self, view: dict[str, Any]) -> None:
        if self._frames:
            self._position_ms = max(0., min(float(self._total_ms), float(view["position"])))
            sample = min(int(view["sample"]), len(self._frames) - 1)
            # Preserve zero-duration source samples too when the same timeline is retained.
            matching_sample = (self._starts[sample] <= self._position_ms <= self._starts[sample] + self._durations[sample])
            self._update_position(reveal=False, frame_index=sample if matching_sample else None)
            self.timeline.set_selection(view["selected"], anchor=view.get("anchor"), explicit=view["explicit"])
            self.timeline._explicit_selection = bool(view["explicit"])
        self.timeline_zoom.setValue(view["zoom"])
        # Reapply even when the slider value is unchanged: set_clip resets scale.
        self.timeline.set_scale(view["zoom"])
        for group in self.timeline.GROUP_LABELS:
            self.timeline.set_group_collapsed(group, group in view.get("collapsed_groups", self.timeline._collapsed_groups))
        hidden = set(view.get("hidden_tracks", ()))
        for track in self.timeline.layer_tracks:
            self.timeline.set_track_visible(track["key"], track["key"] not in hidden)
        for name in ("clothes", "effects", "scene", "checker", "origin"):
            if name in view:
                getattr(self, name + "_check").setChecked(view[name])
        self._layers_changed()
        self.timeline.horizontalScrollBar().setValue(view["scroll"])
        self.timeline.verticalScrollBar().setValue(view.get("vertical_scroll", 0))
        if "speed" in view:
            index = self.speed_combo.findData(view["speed"])
            if index >= 0:
                self.speed_combo.setCurrentIndex(index)
        if "loop" in view:
            self.loop_check.setChecked(view["loop"])
        if "preview_zoom" in view:
            self.preview._zoom = view["preview_zoom"]
            camera = view.get("camera")
            self.preview._camera_center = QPointF(*camera) if camera is not None else None
            self.preview.update()
            with QSignalBlocker(self.zoom_combo):
                index = self.zoom_combo.findData(view["preview_zoom"])
                if index >= 0:
                    self.zoom_combo.setCurrentIndex(index)
        if view["playing"]:
            self.play()
        else:
            self.pause()

    def _uses_fixed_skill_outfit(self, source_kind: str | None = None) -> bool:
        return SOURCE_SKILL_FIXED_OUTFIT and (source_kind or self._source_kind) == "system" and self._local_action is None

    def _remember_skill_view(self) -> None:
        if self._active_skill_key is None:
            return
        self._skill_views[self._active_skill_key] = self._capture_playback_view()
        if self._active_skill_root is not None:
            self._skill_last_variants[self._active_skill_root] = self._active_skill_route
        # Internal pause/clear operations must not overwrite the snapshot.
        self._active_skill_key = None
        self._active_skill_root = None
        self._active_skill_route = ""

    def _sync_active_skill_clips(self) -> None:
        if hasattr(self.service, "set_active_skill_clips"):
            clips = tuple(clip for clip in (self._clip, self._local_source_clip) if clip is not None)
            self.service.set_active_skill_clips(clips)

    def _maybe_auto_play(self) -> None:
        sequence = str(value(self._clip, "sequence_source", ""))
        if (not self._auto_play_continuous or len(self._frames) < 2 or self._total_ms <= 0
                or sequence not in ("animation_script", "client_replay", "local_action", "visual_template")):
            return
        explicit_timing = all(value(frame, "duration_ms") is not None for frame in self._frames)
        preview_timing = sequence in ("client_replay", "visual_template") and (
            value(self._clip, "preview_frame_ms") is not None
            or all(value(frame, "preview_duration_ms") is not None for frame in self._frames))
        if explicit_timing or preview_timing:
            self.play()

    def _recording_outfit_error(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._load_generation:
            self.edit_status.setText("此搭配暫時無法套用；目前畫面與播放狀態保留。")
            self.edit_status.setToolTip(message)

    def _configure_wardrobe_for_clip(self) -> None:
        sequence = str(value(self._clip, "sequence_source", ""))
        self.wardrobe_panel.set_context_hint("")
        if self._clip is not None and self._uses_fixed_skill_outfit():
            self.wardrobe_panel.setEnabled(bool(value(self._wardrobe, "slots", ())))
            message = "技能使用來源搭配；先選服裝，複製人物到我的動作後套用。"
            self.wardrobe_panel.set_context_hint(message)
            self.wardrobe_panel.setToolTip(message + "\n來源的圖片順序、座標與時長保留。")
            self._configure_supported_slots()
        elif sequence == "client_replay":
            supported = bool(value(self._clip, "can_override_outfit", False))
            self.wardrobe_panel.setEnabled(supported and bool(value(self._wardrobe, "slots", ())))
            message = "此錄製的角色可換裝" if supported else "此錄製尚無可用的換裝對應，保留原套裝"
            if supported and "partial" in str(value(self._clip, "outfit_status", "")).lower():
                message = "部分角色樣本可換裝，其餘保留來源"
            elif not supported and str(value(self._job, "variant_kind", "")) == "transformation":
                message = "變身角色尚無分件換裝對應，保留來源"
            self.wardrobe_panel.summary.setText(message)
            diagnostics = tuple(value(self._clip, "outfit_diagnostics", ()))
            self.wardrobe_panel.setToolTip("\n".join((message, *map(str, diagnostics))))
            if supported:
                self._configure_supported_slots(tuple(value(self._clip, "outfit_supported_slots", ())))
        elif sequence in ("candidate_image_sheet", "metadata_only") or (
                self._clip is not None and sequence not in ("local_action", "visual_template", "image_slice")
                and not value(self._clip, "body_sheet_id", "")):
            self.wardrobe_panel.setEnabled(False)
            self.wardrobe_panel.summary.setText("此資源沒有已核實的可換裝身體表。")
            self.wardrobe_panel.setToolTip("選擇基礎動作、身體切片或我的動作後可換裝。")
        else:
            self.wardrobe_panel.setEnabled(bool(value(self._wardrobe, "slots", ())))
            self.wardrobe_panel.setToolTip("")
            self._configure_supported_slots()
            self.wardrobe_panel._update_summary()

    def _configure_supported_slots(self, supported: tuple[str, ...] | None = None) -> None:
        available = {str(value(slot, "id", "")) for slot in value(self._wardrobe, "slots", ())}
        allowed = available if supported is None else available.intersection(supported)
        for slot_id, button in self.wardrobe_panel.slot_buttons.items():
            button.setEnabled(slot_id in allowed)

    def _refresh_outfit_presets(self, selected: str = "") -> None:
        self._session = wardrobe_states.migrate_legacy_presets(self._session, self._library)
        source_key = str(value(self._wardrobe, "source_key", ""))
        presets = tuple(preset for preset in self._session.wardrobe_presets
            if preset.state.character_id == self._character_id() and preset.state.source_key in ("", source_key))
        self.wardrobe_panel.set_presets(presets, selected)
        self._preset_thumbnail_generation += 1
        generation = self._preset_thumbnail_generation
        if not presets or self._wardrobe is None or not hasattr(self.service, "outfit_standing_thumbnail"):
            return
        character_id, wardrobe = self._character_id(), self._wardrobe
        for preset in presets:
            if preset.id in self.wardrobe_panel._preset_thumbnails:
                continue
            restored = wardrobe_states.restore_character_state(wardrobe, preset.state)
            outfit = wardrobe_states.to_render_outfit(wardrobe, restored.state)
            worker = _ReadWorker(lambda progress, outfit=outfit: self.service.outfit_standing_thumbnail(character_id, outfit, progress))
            worker.signals.result.connect(lambda cell, preset_id=preset.id: self._preset_thumbnail_loaded(generation, preset_id, cell))
            self._start_worker(worker)

    def _preset_thumbnail_loaded(self, generation: int, preset_id: str, cell: Any) -> None:
        if not self._closed and generation == self._preset_thumbnail_generation:
            self.wardrobe_panel.set_preset_thumbnail(preset_id, cell)

    def save_outfit_preset(self, label: str) -> None:
        if self._wardrobe_state is None:
            return
        self.wardrobe_panel.flush_pending_clicks()
        try:
            if self._session_error or not self._wardrobe_writable:
                self.edit_status.setText(self._session_error or "來源缺少，原有搭配狀態保留，未覆寫保存。")
                return
            preset = wardrobe_states.new_wardrobe_preset(self._wardrobe_state, label or None)
            self._session = self._session.upsert_preset(preset)
            self._session_dirty = True
            self._flush_wardrobe_state()
            if self._session_dirty or self._session_error:
                return
            self._refresh_outfit_presets(preset.id)
            self.wardrobe_panel.preset_name.setText(preset.label)
            self.edit_status.setText(f"搭配「{preset.label}」已保存，包含顯隱、預設還原狀態與選款頁碼。")
        except (ValueError, OSError) as exc:
            self.edit_status.setText(str(exc))

    def _select_outfit_preset(self, preset_id: str) -> None:
        preset = next((item for item in self._session.wardrobe_presets
                       if item.id == preset_id and item.state.character_id == self._character_id()), None)
        if preset is not None and self._wardrobe is not None:
            self._mark_wardrobe_mode(False)
            self.wardrobe_panel.flush_pending_clicks()
            restored = wardrobe_states.restore_character_state(self._wardrobe, preset.state)
            self._wardrobe_writable = restored.writable
            self._wardrobe_missing = tuple(restored.missing_sources)
            self.wardrobe_panel.preset_name.setText(preset.label)
            self._apply_wardrobe_state(restored.state)
            if not restored.writable:
                self.edit_status.setText("搭配有缺少的款式，對應部位已關閉；原有狀態保留且不覆寫。")

    def _persist_library(self, library: Any) -> bool:
        if self._library_error:
            self.edit_status.setText(self._library_error)
            return False
        try:
            self.library_store.save(library)
            self._library = library
            return True
        except (ValueError, OSError) as exc:
            self.edit_status.setText(f"未儲存本機變更：{exc}")
            return False

    def _refresh_my_actions(self, selected: str = "") -> None:
        with QSignalBlocker(self.my_action_list):
            self.my_action_list.clear()
            for action in self._library.actions:
                if action.character_id != self._character_id():
                    continue
                item = QListWidgetItem(action.label)
                item.setData(Qt.ItemDataRole.UserRole, action)
                item.setToolTip(f"{len(action.segments)} 段 · {action.duration_ms:,} ms · 本機動作")
                self.my_action_list.addItem(item)
                if action.id == selected:
                    self.my_action_list.setCurrentItem(item)

    def _my_action_changed(self, current: QListWidgetItem | None, previous: QListWidgetItem | None = None) -> None:
        if current is None:
            return
        action = current.data(Qt.ItemDataRole.UserRole)
        if action.character_id != self._character_id():
            return
        with QSignalBlocker(self.action_list), QSignalBlocker(self.basic_action_list):
            self.action_list.setCurrentRow(-1)
            self.basic_action_list.setCurrentRow(-1)
        self.local_name.setText(action.label)
        self._request_local_action(action, (0,))

    def create_local_action(self) -> None:
        if not self._character_id():
            self.edit_status.setText("請先選擇角色。")
            return
        table = self.pose_table_combo.currentData()
        try:
            action = projects.new_action(self._character_id(), self.local_name.text().strip() or "新動作",
                                         body_sheet_id=str(value(table, "id", "")))
            self._commit_local_action(action, (), message="已建立本機動作；在切片索引選圖後，按「加入我的動作」。")
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def save_local_action(self) -> None:
        if self._local_action is None:
            self.edit_status.setText("系統資源唯讀；請先 Ctrl+D 備份或新建本機動作。")
            return
        try:
            action = projects.rename_action(self._local_action, self.local_name.text())
            self._commit_local_action(action, self.timeline.selected_segment_indices, message=f"「{action.label}」已儲存到本機。")
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def _current_source_ref(self) -> Any:
        if self._source_ref is not None:
            return self._source_ref
        return projects.SourceClipRef(self._character_id(), str(value(self._job, "id", "body")),
                                      self._loaded_action_id or "source-inspection", str(value(self._clip, "selected_variant", "")))

    def duplicate_current_action(self) -> None:
        if self._clip is None or self._local_action is not None:
            self.edit_status.setText("請先選擇要備份的系統動作。")
            return
        try:
            action = projects.duplicate_clip(self._clip, self._current_source_ref(),
                                             label=f"{value(self._clip, 'label', '動作')} 副本",
                                             body_sheet_id=str(value(self._clip, "body_sheet_id", "")))
            self._commit_local_action(action, self.timeline.selected_segment_indices,
                                      message="已備份到我的動作。接下來修改本機段落；系統序列與遊戲來源保持唯讀。")
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def copy_character_to_local_action(self) -> None:
        if self._clip is None or not self._frames:
            self.edit_status.setText("請先選擇有人物圖層的來源動作。")
            return
        try:
            copier = getattr(projects, "duplicate_character_clip", None)
            if copier is None:
                raise ValueError("人物來源複製介面尚未準備完成。")
            selected = self.timeline.selected_segment_indices if self.timeline.has_explicit_selection else None
            action = copier(self._clip, self._current_source_ref(), selected or None,
                            label=str(value(self._clip, "label", "人物")) + " · 人物",
                            outfit=(deepcopy(self._outfit) if self._uses_fixed_skill_outfit() else
                                    None if value(self._clip, "sequence_source") == "client_replay"
                                    and value(self._clip, "outfit_status") == "recorded_outfit" else deepcopy(self._outfit)),
                            hidden_tracks=self.timeline.hidden_tracks,
                            clothes_visible=self.clothes_check.isChecked(),
                            source_key=str(value(self._source_preferences, "source_key", "")))
            self._commit_local_action(action, (0,) if action.segments else (),
                                     message="已加入人物與來源時間參照，套用目前衣櫃；技能特效已排除。可在我的動作繼續換裝。")
        except (ValueError, TypeError) as exc:
            self.edit_status.setText(str(exc))

    def copy_selected_segments(self) -> None:
        if self._source_kind == "slice" and self.pose_browser.has_explicit_selection:
            try:
                self._copy_pose_selection()
            except ValueError as exc:
                self.edit_status.setText(str(exc))
            return
        selected = self.timeline.selected_segment_indices
        if not selected or self._clip is None:
            self.edit_status.setText("先在時間軸選擇要複製的段落。")
            return
        try:
            clipboard = (projects.copy_segments(self._local_action, selected) if self._local_action is not None else
                         projects.copy_clip_segments(self._clip, self._current_source_ref(), selected,
                                                     body_sheet_id=str(value(self._clip, "body_sheet_id", ""))))
            QApplication.clipboard().setText(projects.clipboard_to_json(clipboard))
            self._clipboard = clipboard
            self.edit_status.setText(f"已複製 {len(clipboard.segments)} 段，包含圖索引與持續時間。")
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def paste_selected_segments(self) -> None:
        target = self._local_action or (self._slice_target[0] if self._source_kind == "slice" and self._slice_target else None)
        if target is None:
            self.edit_status.setText("系統段唯讀；Ctrl+D 備份到我的動作後才可插入。")
            return
        try:
            clipboard = projects.clipboard_from_json(QApplication.clipboard().text())
            selected = self.timeline.selected_segment_indices if self._local_action is not None else self._slice_target[1]
            anchor = max(selected) if selected else (len(target.segments) - 1 if target.segments else None)
            action = projects.paste_segments(target, clipboard, after_index=anchor,
                                             image_counts=self._image_counts() or None)
            first = 0 if anchor is None else anchor + 1
            self._commit_local_action(action, tuple(range(first, first + len(clipboard.segments))),
                                      message=f"已在選中段之後插入 {len(clipboard.segments)} 段，原段落未覆蓋。")
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def delete_selected_segments(self) -> None:
        if self._local_action is None:
            self.edit_status.setText("系統段唯讀；Ctrl+D 備份後才可刪除本機段落。")
            return
        selected = self.timeline.selected_segment_indices
        if not selected:
            return
        try:
            action = projects.delete_segments(self._local_action, selected)
            remaining = (min(min(selected), len(action.segments) - 1),) if action.segments else ()
            self._commit_local_action(action, remaining, message=f"已刪除 {len(selected)} 個本機段落。")
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def insert_selected_slice(self) -> None:
        target = self._local_action if self._local_action is not None else (self._slice_target[0] if self._slice_target else None)
        if target is None:
            self.edit_status.setText("先在「我的動作」新建或開啟一個本機動作。")
            return
        table = self.pose_table_combo.currentData()
        if table is None:
            return
        try:
            selected = self.timeline.selected_segment_indices if self._local_action is not None else self._slice_target[1]
            anchor = max(selected) if selected else (len(target.segments) - 1 if target.segments else None)
            action = projects.insert_pose(target, str(value(table, "id")), self.slice_index.value(), 100,
                                           after_index=anchor, image_count=int(value(table, "frame_count", 0)))
            self._commit_local_action(action, (0 if anchor is None else anchor + 1,), message="已加入選中身體切片，初始持續時間 100 ms，可在時間軸上方修改。")
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def apply_segment_changes(self) -> None:
        if self._local_action is None:
            self.edit_status.setText("系統圖索引與時長唯讀；Ctrl+D 備份後可編輯本機版本。")
            return
        selected = self.timeline.selected_segment_indices
        if not selected:
            return
        try:
            action = self._local_action
            image_index = self.segment_image_index.value()
            for index in selected:
                sheet_id = action.segments[index].body_sheet_id or action.body_sheet_id
                options = {"duration_ms": self.segment_duration.value(), "image_count": self._image_counts().get(sheet_id)}
                if value(action.segments[index], "render_mode") != "source_samples":
                    options["image_index"] = None if image_index < 0 else image_index
                action = projects.update_segment(action, index, **options)
            self._commit_local_action(action, selected, message=f"已更新 {len(selected)} 個本機段落的圖索引與持續時間。")
        except ValueError as exc:
            self.edit_status.setText(str(exc))

    def _commit_local_action(self, action: Any, selection: Any, *, message: str) -> None:
        projects.validate_action(action, self._image_counts() or None)
        library = self._library.upsert_action(action)
        if not self._persist_library(library):
            return
        self._refresh_my_actions(action.id)
        self.local_name.setText(action.label)
        self.resource_tabs.setCurrentWidget(self.local_page)
        self._request_local_action(action, selection)
        self.edit_status.setText(message)

    def _request_local_action(self, action: Any, selection: Any = (), *, preserve_playback: bool = False) -> None:
        self._remember_skill_view()
        source_clip = self._clip
        if value(source_clip, "sequence_source") == "client_replay":
            self._local_source_clip = source_clip
        elif any(value(segment, "render_mode") == "source_samples" for segment in action.segments):
            source_clip = self._local_source_clip
        else:
            self._local_source_clip = None
        self._sync_active_skill_clips()
        self._stop_pose_preview()
        if not preserve_playback:
            self.pause()
        self._load_generation += 1
        generation = self._load_generation
        if self._load_worker:
            self._load_worker.cancel()
        self._local_action = action
        self._slice_target = None
        with QSignalBlocker(self.basic_action_list), QSignalBlocker(self.action_list):
            self.basic_action_list.setCurrentRow(-1)
            self.action_list.setCurrentRow(-1)
        self._source_kind = "local"
        self._source_ref = action.source_ref
        selected = tuple(selection)
        zoom = self.timeline_zoom.value()
        definition = projects.local_action_to_definition(action)
        outfit = deepcopy(self._outfit) or None
        if not action.segments:
            from .contracts import Clip
            self._local_action_loaded(generation, action, Clip(action.label, (), timing_source="authored",
                sequence_source="local_action", body_sheet_id=action.body_sheet_id), selected, zoom, preserve_playback)
            return
        if not hasattr(self.service, "build_custom_clip"):
            self.edit_status.setText("此資料服務尚不支援本機動作預覽；本機定義已保留。")
            self._selection_changed(selected)
            return
        parameters = inspect.signature(self.service.build_custom_clip).parameters
        options = {"outfit": outfit}
        if "source_clip" in parameters:
            options["source_clip"] = source_clip
        def read(progress: Callable[..., None]) -> Any:
            return self.service.build_custom_clip(action.character_id, definition,
                **({"progress": progress} if "progress" in parameters else {}), **options)
        worker = _ReadWorker(read)
        self._load_worker = worker
        worker.signals.result.connect(lambda clip: self._local_action_loaded(generation, action, clip, selected, zoom, preserve_playback))
        worker.signals.error.connect(lambda message: self._recording_outfit_error(generation, message)
                                     if preserve_playback else self._load_error(generation, message))
        self._start_worker(worker, "套用本機動作時裝" if preserve_playback else "載入我的動作",
                           lambda: self._request_local_action(action, selected, preserve_playback=preserve_playback))

    def _local_action_loaded(self, generation: int, action: Any, clip: Any, selected: tuple[int, ...], zoom: int,
                             preserve_playback: bool = False) -> None:
        if self._closed or generation != self._load_generation:
            return
        playback_view = self._capture_playback_view() if preserve_playback else None
        self.set_clip(clip, local_action=action, source_ref=action.source_ref)
        self._source_kind = "local"
        self.timeline.set_editable(True)
        self.timeline_title.setText("我的動作")
        self.mode_badge.setText("本機動作")
        self.mode_summary.setText("我的動作 · 本機自訂時間")
        self.timeline_zoom.setValue(zoom)
        self.timeline.set_selection(selected, anchor=selected[-1] if selected else 0, explicit=False)
        if selected and self._frames:
            segment = self.timeline.segments[min(selected[-1], len(self.timeline.segments) - 1)] if self.timeline.segments else None
            self.select_frame(segment.first_sample if segment is not None else 0, keep_selection=True)
        if not action.segments:
            self.preview.set_message("新動作還沒有段落", "到「切片索引」選擇身體圖，再按「加入我的動作」。")
            self.timeline.set_empty_message("尚無本機段落；可從切片索引加入，或 Ctrl+V 插入複製的段落。")
        self._selection_changed(self.timeline.selected_segment_indices)
        if playback_view is not None:
            self._restore_playback_view(playback_view)
        else:
            self._maybe_auto_play()

    def _selection_changed(self, selected: Any) -> None:
        selected = tuple(selected)
        editable = self._local_action is not None
        self.copy_character_button.setEnabled(bool(self._frames))
        self.edit_mode_label.setText("我的動作 · 可編輯" if editable else "系統資源 · 唯讀")
        self.duplicate_action_button.setEnabled(bool(self._frames) and not editable)
        raw_selection = self._source_kind == "slice" and self.pose_browser.has_explicit_selection
        self.copy_segments_button.setEnabled(bool(self.pose_browser.selected_indices) if raw_selection else bool(self._frames) and bool(selected))
        self.paste_segments_button.setEnabled(editable or (self._source_kind == "slice" and self._slice_target is not None))
        self.delete_segments_button.setEnabled(editable and bool(selected))
        self.segment_image_index.setEnabled(editable and bool(selected))
        if editable and any(value(self._local_action.segments[index], "render_mode") == "source_samples"
                            for index in selected if 0 <= index < len(self._local_action.segments)):
            self.segment_image_index.setEnabled(False)
            self.segment_image_index.setToolTip("人物來源段保留所有原樣本索引；可調整本機段持續時間。")
        self.segment_duration.setEnabled(editable and bool(selected))
        self.apply_segment_button.setEnabled(editable and bool(selected))
        self.save_action_button.setEnabled(editable)
        self.slice_insert_button.setEnabled((editable or self._slice_target is not None) and self.pose_table_combo.count() > 0)
        if not selected:
            return
        index = selected[-1]
        if editable and 0 <= index < len(self._local_action.segments):
            segment = self._local_action.segments[index]
            image_index, duration = segment.image_index, segment.duration_ms
            self._pose_insert_duration_ms = int(duration)
            maximum = self._image_counts().get(segment.body_sheet_id or self._local_action.body_sheet_id, 1000000) - 1
        elif 0 <= index < len(self.timeline.segments):
            segment = self.timeline.segments[index]
            frame = self._frames[segment.first_sample]
            image_index, duration = value(frame, "image_index"), segment.duration_ms
            maximum = 999999
        else:
            return
        with QSignalBlocker(self.segment_image_index), QSignalBlocker(self.segment_duration):
            self.segment_image_index.setMaximum(max(-1, maximum))
            self.segment_image_index.setValue(-1 if image_index is None else int(image_index))
            self.segment_duration.setValue(int(duration))

    def _build_source_dialog(self) -> None:
        self.source_dialog = QDialog(self)
        self.source_dialog.setObjectName("sourceDialog")
        self.source_dialog.setWindowTitle("資料來源")
        self.source_dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.source_dialog.setFont(self.font())
        self.source_dialog.setStyleSheet(STYLE)
        self.source_dialog.resize(940, 720)
        self.source_dialog.setMinimumSize(720, 560)
        layout = QVBoxLayout(self.source_dialog)
        layout.setContentsMargins(22, 20, 22, 17)
        layout.setSpacing(10)
        layout.addWidget(_label("遊戲資料夾", "sectionTitle"))
        folder_row = QHBoxLayout()
        folder_row.setSpacing(8)
        self.root_path = QLineEdit()
        self.root_path.setObjectName("rootPath")
        self.root_path.setReadOnly(True)
        folder_row.addWidget(self.root_path, 1)
        self.choose_button = QPushButton("選擇資料夾")
        self.choose_button.setObjectName("chooseFolderButton")
        self.choose_button.clicked.connect(self.choose_folder)
        folder_row.addWidget(self.choose_button)
        self.scan_button = QPushButton("重新掃描")
        self.scan_button.setObjectName("scanButton")
        self.scan_button.clicked.connect(self.scan)
        folder_row.addWidget(self.scan_button)
        layout.addLayout(folder_row)
        self.status_label = _label("尚未掃描資料來源", "scanStatus", wrap=True)
        layout.addWidget(self.status_label)
        layout.addWidget(self.loading_panel)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        layout.addWidget(_label("預載角色 · 未勾選角色仍可按需切換", "sectionTitle"))
        preload_scroll = QScrollArea()
        preload_scroll.setObjectName("sourcePreloadChoices")
        preload_scroll.setFrameShape(QFrame.Shape.NoFrame)
        preload_scroll.setWidgetResizable(True)
        preload_scroll.setMinimumHeight(48)
        preload_scroll.setMaximumHeight(122)
        preload_content = QWidget()
        self.preload_grid = QGridLayout(preload_content)
        self.preload_grid.setContentsMargins(0, 1, 0, 1)
        self.preload_grid.setHorizontalSpacing(12)
        self.preload_grid.setVerticalSpacing(7)
        preload_scroll.setWidget(preload_content)
        layout.addWidget(preload_scroll)
        layout.addWidget(_label("先顯示上次使用角色；第一張畫面出現後，再預載其他已勾選角色。", "muted"))
        self.show_metadata_check = _CheckBox("技能列表顯示「資料說明」條目")
        self.show_metadata_check.setObjectName("showMetadataSkills")
        self.show_metadata_check.setChecked(self._show_metadata_skills)
        self.show_metadata_check.setToolTip("來源資料始終保留；只調整技能列表的顯示。")
        self.show_metadata_check.toggled.connect(self._metadata_visibility_changed)
        layout.addWidget(self.show_metadata_check)
        script_row = QHBoxLayout()
        script_row.addWidget(_label("動畫腳本", "sectionTitle"))
        self.scripts_button = QToolButton()
        self.scripts_button.setObjectName("scriptsSourceButton")
        self.scripts_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        scripts_menu = QMenu(self.scripts_button)
        scripts_menu.addAction("選擇已解開的動畫腳本資料夾…", self.choose_scripts_folder)
        scripts_menu.addAction("使用客戶端 Script.pvf", self.use_client_scripts)
        self.scripts_button.setMenu(scripts_menu)
        script_row.addWidget(self.scripts_button, 1)
        layout.addLayout(script_row)
        layout.addSpacing(4)
        clip_row = QHBoxLayout()
        self.clip_title = _label("尚未載入資源", "clipTitle")
        self.clip_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        clip_row.addWidget(self.clip_title, 1)
        self.mode_badge = _label("尚未載入", "modeBadge")
        clip_row.addWidget(self.mode_badge)
        layout.addLayout(clip_row)
        self.clip_subtitle = _label("從主畫面選擇資源後，可查看完整來源。", "clipSubtitle", wrap=True)
        layout.addWidget(self.clip_subtitle)
        self.sheet_selector = QWidget()
        sheet_row = QHBoxLayout(self.sheet_selector)
        sheet_row.setContentsMargins(0, 0, 0, 0)
        sheet_row.addWidget(_label("目前圖片表", "sectionTitle"))
        self.sheet_combo = QComboBox()
        self.sheet_combo.setObjectName("sheetCombo")
        self.sheet_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.sheet_combo.setMinimumContentsLength(12)
        self.sheet_combo.currentIndexChanged.connect(self._variant_changed)
        sheet_row.addWidget(self.sheet_combo, 1)
        self.sheet_selector.hide()
        layout.addWidget(self.sheet_selector)
        self.current_frame_info = _label("", "muted", wrap=True)
        self.current_frame_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.current_frame_info.hide()
        layout.addWidget(self.current_frame_info)
        layout.addWidget(_label("檔案與公開來源 · 可選取複製", "sectionTitle"))
        self.source_detail = QPlainTextEdit()
        self.source_detail.setObjectName("sourcePaths")
        self.source_detail.setReadOnly(True)
        self.source_detail.setMinimumHeight(70)
        self.source_detail.setMaximumHeight(104)
        self.source_detail.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.source_detail.setPlaceholderText("尚未提供來源路徑。")
        layout.addWidget(self.source_detail)
        layout.addWidget(_label("詳細來源與限制 · 可捲動閱讀", "sectionTitle"))
        self.resource_detail = QPlainTextEdit()
        self.resource_detail.setObjectName("resourceDetail")
        self.resource_detail.setReadOnly(True)
        self.resource_detail.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.resource_detail.setAccessibleName("完整來源與說明，可捲動及複製")
        self.resource_detail.setPlaceholderText("選擇資源後，可在這裡查看完整說明。")
        layout.addWidget(self.resource_detail, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("關閉")
        buttons.rejected.connect(self.source_dialog.close)
        layout.addWidget(buttons)

    def show_source_dialog(self) -> None:
        self.source_dialog.show()
        self.source_dialog.raise_()
        self.source_dialog.activateWindow()

    def _transport_button(self, icon: QStyle.StandardPixmap, tooltip: str,
                          callback: Callable[[], None]) -> QToolButton:
        button = QToolButton()
        button.setIcon(self.style().standardIcon(icon))
        button.setIconSize(QSize(17, 17))
        button.setFixedSize(34, 34)
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.clicked.connect(callback)
        return button

    def _connect_shortcuts(self) -> None:
        self._shortcuts = []
        for key, repeat, callback in ((Qt.Key.Key_Space, False, self.toggle_playback),
                              (Qt.Key.Key_Left, True, lambda: self.step_key(-1)),
                              (Qt.Key.Key_Right, True, lambda: self.step_key(1)),
                              ("Shift+Left", True, lambda: self.step_frame(-1)),
                              ("Shift+Right", True, lambda: self.step_frame(1)),
                              (Qt.Key.Key_Home, False, lambda: self.select_frame(0)),
                              (Qt.Key.Key_End, False, lambda: self.select_frame(len(self._frames) - 1)),
                              ("Ctrl+D", False, self.duplicate_current_action),
                              ("Ctrl+C", False, self.copy_selected_segments),
                              ("Ctrl+V", False, self.paste_selected_segments),
                              (Qt.Key.Key_Delete, False, self.delete_selected_segments)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setAutoRepeat(repeat)
            shortcut.activated.connect(lambda callback=callback: self._keyboard_action(callback))
            self._shortcuts.append(shortcut)

    def _keyboard_action(self, callback: Callable[[], None]) -> None:
        if self._text_input_has_focus():
            return
        callback()

    @staticmethod
    def _text_input_has_focus() -> bool:
        focused = QApplication.focusWidget()
        while focused is not None:
            if isinstance(focused, (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)):
                return True
            if isinstance(focused, QComboBox) and focused.isEditable():
                return True
            focused = focused.parentWidget()
        return False

    def _focus_changed(self, previous: QWidget | None, current: QWidget | None) -> None:
        enabled = not self._text_input_has_focus()
        for shortcut in self._shortcuts:
            shortcut.setEnabled(enabled)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        return super().eventFilter(watched, event)

    def choose_folder(self) -> None:
        parent = self.source_dialog if self.source_dialog.isVisible() else self
        folder = QFileDialog.getExistingDirectory(parent, "選擇 DFO 遊戲資料夾", self.root_path.text(),
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.ReadOnly | QFileDialog.Option.DontUseNativeDialog)
        if folder:
            self.root_path.setText(folder)
            self.scan()

    def _update_scripts_button(self) -> None:
        self.scripts_button.setVisible(hasattr(self.service, "set_scripts_root"))
        name = ntpath.basename(ntpath.normpath(self._scripts_root)) if self._scripts_root else "客戶端 Script.pvf"
        self.scripts_button.setText(f"動畫腳本：{name}")
        self.scripts_button.setToolTip(self._scripts_root or "使用遊戲資料夾內的 Script.pvf。也可選擇已解開的動畫腳本資料夾。")

    def choose_scripts_folder(self) -> None:
        parent = self.source_dialog if self.source_dialog.isVisible() else self
        folder = QFileDialog.getExistingDirectory(parent, "選擇已解開的動畫腳本資料夾", self._scripts_root or self.root_path.text(),
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.ReadOnly | QFileDialog.Option.DontUseNativeDialog)
        if folder:
            self.set_scripts_folder(folder)

    def use_client_scripts(self) -> None:
        self.set_scripts_folder("")

    def set_scripts_folder(self, folder: str) -> None:
        if not hasattr(self.service, "set_scripts_root"):
            return
        self.pause()
        for worker in (self._scan_worker, self._load_worker):
            if worker:
                worker.cancel()
        self._scripts_root = str(folder)
        self.settings.setValue("scriptsRoot", self._scripts_root)
        self._update_scripts_button()
        self.scan()

    def scan(self) -> None:
        self._remember_skill_view()
        if getattr(self, "pose_template_panel", None) is not None:
            self.pose_template_panel.close()
        self._stop_pose_preview()
        self._cancel_wardrobe_page()
        self.wardrobe_panel.flush_pending_clicks()
        self._flush_wardrobe_state()
        self._skill_generation += 1
        root = self.root_path.text().strip()
        if not root:
            return
        self.pause()
        self._scan_generation += 1
        self._catalog_generation += 1
        self._load_generation += 1
        self._character_generation += 1
        self._first_frame_painted = False
        self._skill_after_first_frame = False
        self._loaded_characters.clear()
        self._preload_queue.clear()
        generation = self._scan_generation
        for worker in tuple(self._workers.values()):
            if worker:
                worker.cancel()
        self._character_worker = self._background_worker = None
        self._clear_clip()
        self._snapshot = None
        with QSignalBlocker(self.character_combo), QSignalBlocker(self.job_combo):
            self.character_combo.clear()
            self.job_combo.clear()
        self.action_list.clear()
        self.actions_heading.setText("技能 / 動作")
        self.character_combo.setEnabled(False)
        self.job_combo.setEnabled(False)
        self.scan_button.setEnabled(False)
        self.progress.setRange(0, 0)
        self.status_label.setText("正在讀取資源目錄… 可隨時改選資料夾。")
        self.mode_summary.setText("正在掃描資料來源…")
        self.preview.set_message("正在讀取資源目錄", "網路資料夾可能需要一些時間。介面仍可操作。")
        self.settings.setValue("sourceRoot", root)
        scripts_root = self._scripts_root

        def read(progress: Callable[..., None]) -> Any:
            if hasattr(self.service, "set_scripts_root"):
                self.service.set_scripts_root(scripts_root or None)
            method = getattr(self.service, "open_source", self.service.scan if hasattr(self.service, "scan") else None)
            return method(root, progress)

        worker = _ReadWorker(read)
        self._scan_worker = worker
        worker.signals.progress.connect(lambda message: self._scan_progress(generation, message))
        worker.signals.result.connect(lambda result: self._scan_complete(generation, result))
        worker.signals.error.connect(lambda message: self._scan_error(generation, message))
        self._start_worker(worker)

    def _start_worker(self, worker: _ReadWorker, label: str = "讀取本機資源",
                      retry: Callable[[], None] | None = None) -> None:
        worker_id = id(worker)
        self._workers[worker_id] = worker
        now = time.monotonic()
        self._loading_states[worker_id] = {"started": now, "updated": now, "message": label,
                                          "cancelled": False, "error": False, "retry": retry}
        self._loading_last_message = ""
        self._loading_last_error = False
        if retry is not None:
            self._loading_retry = retry
        worker.signals.progress.connect(lambda message: self._worker_loading_progress(worker_id, message))
        worker.signals.error.connect(lambda message: self._worker_loading_error(worker_id, message))
        worker.signals.finished.connect(lambda: self._worker_loading_finished(worker_id))
        self._loading_timer.start()
        self._worker_loading_progress(worker_id, label)
        self._pool.start(worker)

    def _worker_loading_progress(self, worker_id: int, message: str) -> None:
        state = self._loading_states.get(worker_id)
        if state is not None and not state["cancelled"]:
            state.update(message=message, updated=time.monotonic())
            count = re.search(r"讀取圖片\s*[:：]?\s*(\d+)\s*/\s*(\d+)", message)
            if count and 0 <= int(count[1]) <= int(count[2]) and int(count[2]) > 0:
                state["image_counter"] = (int(count[1]), int(count[2]))
            self._refresh_loading_info()

    def _worker_loading_error(self, worker_id: int, message: str) -> None:
        state = self._loading_states.get(worker_id)
        if state is not None and not state["cancelled"]:
            state.update(message=message, error=True)
            self._loading_last_message = "載入失敗：" + message
            self._loading_last_error = True
            self._refresh_loading_info()

    def _worker_loading_finished(self, worker_id: int) -> None:
        self._workers.pop(worker_id, None)
        state = self._loading_states.pop(worker_id, None)
        if state is not None and not self._loading_last_error:
            self._loading_last_message = "已取消載入" if state["cancelled"] else "載入完成"
        if not self._loading_states:
            self._loading_timer.stop()
            if self._loading_last_message == "載入完成":
                QTimer.singleShot(5000, self._hide_completed_loading)
        self._refresh_loading_info()

    def _hide_completed_loading(self) -> None:
        if not self._loading_states and self._loading_last_message == "載入完成":
            self._loading_last_message = ""
            self._refresh_loading_info()

    def _refresh_loading_info(self) -> None:
        if self._closed or not hasattr(self, "loading_panel"):
            return
        for worker_id, state in self._loading_states.items():
            worker = self._workers.get(worker_id)
            if worker is not None and worker.cancelled.is_set():
                state["cancelled"] = True
        active = list(self._loading_states.values())
        self.loading_panel.setVisible(bool(active or self._loading_last_error or self._loading_last_message == "已取消載入"))
        self.loading_cancel.setVisible(bool(active))
        self.loading_cancel.setEnabled(any(not state["cancelled"] for state in active))
        self.loading_retry.setVisible(not active and self._loading_retry is not None and (
            self._loading_last_error or self._loading_last_message == "已取消載入"))
        self.loading_progress.setVisible(bool(active))
        if active:
            current = max((state for state in active if not state["cancelled"]),
                          key=lambda state: state["updated"], default=max(active, key=lambda state: state["updated"]))
            all_cancelled = all(state["cancelled"] for state in active)
            self.loading_label.setText("正在取消" if all_cancelled else f"載入中 · {len(active)} 項工作")
            self.loading_detail.setText("等待目前讀取返回，可繼續操作。" if all_cancelled else str(current["message"]))
            self.loading_detail.setToolTip(str(current["message"]))
        else:
            self.loading_label.setText(self._loading_last_message)
            self.loading_detail.setText("可選擇其他項目；完整說明可在「資料來源」查看。" if self._loading_last_error else "")
        self.loading_panel.setToolTip(self._loading_last_message if self._loading_last_error else self.loading_detail.text())
        counters = [state["image_counter"] for state in active if not state["cancelled"] and state.get("image_counter")]
        if self._show_loading_info and active:
            text = (f"讀取圖片：{sum(item[0] for item in counters)}/{sum(item[1] for item in counters)}"
                    if counters else "讀取圖片…")
        else:
            text = ""
        self.preview.set_loading_info(text)

    def _cancel_loading(self) -> None:
        if getattr(self, "pose_template_panel", None) is not None:
            self.pose_template_panel.close()
        self._stop_pose_preview()
        self._preload_queue.clear()
        for worker in tuple(self._workers.values()):
            worker.cancel()
            if id(worker) in self._loading_states:
                self._loading_states[id(worker)]["cancelled"] = True
        for name in ("_scan_generation", "_load_generation", "_character_generation", "_catalog_generation",
                     "_skin_generation", "_pose_page_generation", "_wardrobe_page_generation",
                     "_skill_generation", "_icon_index_generation", "_thumbnail_generation", "_preset_thumbnail_generation"):
            setattr(self, name, getattr(self, name) + 1)
        self._scan_worker = self._load_worker = self._character_worker = self._skin_worker = None
        self._pose_page_worker = None
        self._pose_preload_blocked = True
        self._effective_skin_key = None
        if self.local_icon_index.isVisible():
            self.local_icon_index.set_error("已取消載入；可關閉後重新開啟本機圖示索引。")
        self.scan_button.setEnabled(True)
        self.character_combo.setEnabled(True)
        self.job_combo.setEnabled(True)
        self.status_label.setText("已要求取消載入；可重新選擇資料。")
        if not self._frames:
            self.mode_summary.setText("已取消載入")
            self.preview.set_message("已取消載入", "可重新選擇資源；正在進行的檔案讀取會在返回後停止。")
        self._loading_last_message = "已取消載入"
        self._loading_last_error = False
        self._refresh_loading_info()

    def _scan_progress(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._scan_generation:
            self.status_label.setText(message)
            self.source_button.setToolTip(message)

    def _scan_complete(self, generation: int, snapshot: Any) -> None:
        if self._closed or generation != self._scan_generation:
            return
        self._snapshot = snapshot
        self.progress.setRange(0, 1)
        self.progress.setValue(1)
        self.scan_button.setEnabled(True)
        self.character_combo.setEnabled(True)
        self.job_combo.setEnabled(True)
        characters = tuple(value(snapshot, "characters", ()))
        self._loaded_characters = {str(value(character, "id", "")): character for character in characters
                                   if value(character, "loaded", True)}
        source_key = str(value(snapshot, "source_key", "")) or self.root_path.text().strip() or "local-source"
        available_ids = tuple(str(value(character, "id", "")) for character in characters)
        preferences_function = wardrobe_states.source_preferences
        if "available_ids" in inspect.signature(preferences_function).parameters:
            self._source_preferences = preferences_function(self._session, source_key, available_ids)
        else:
            self._source_preferences = preferences_function(self._session, source_key)
        self._update_preload_choices(characters)
        ordered = wardrobe_states.ordered_preload(self._source_preferences, available_ids)
        first_id = ordered[0] if ordered else (available_ids[0] if available_ids else "")
        actions = sum(len(value(job, "actions", ())) for character in characters for job in value(character, "jobs", ()))
        notes = tuple(value(snapshot, "notes", ()))
        suffix = f" · {notes[0]}" if notes else ""
        self.status_label.setText(f"找到 {len(characters)} 個角色分類 · {actions} 個可選資源{suffix}")
        self.status_label.setToolTip("\n".join(str(note) for note in notes))
        with QSignalBlocker(self.character_combo):
            self.character_combo.clear()
            for character in characters:
                self.character_combo.addItem(str(value(character, "label", value(character, "id", "角色"))), character)
            if characters:
                self.character_combo.setCurrentIndex(next((i for i, character in enumerate(characters)
                    if value(character, "id") == first_id), 0))
        if characters:
            self._character_changed(self.character_combo.currentIndex())
            self._refresh_preload_queue()
        else:
            self.preview.set_message("沒有找到可讀取的資源", "請選擇包含遊戲圖檔或動畫資料的資料夾。")
            self._show_notes(notes)

    def _scan_error(self, generation: int, message: str) -> None:
        if self._closed or generation != self._scan_generation:
            return
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.scan_button.setEnabled(True)
        self.status_label.setText("無法讀取資料來源 · 可改選資料夾後重試")
        self.mode_summary.setText("資料來源無法讀取 · 可按「資料來源」重試")
        self.preview.set_message("無法讀取資料來源", message)
        self._show_notes((message,))

    def _character_changed(self, index: int) -> None:
        self._remember_skill_view()
        self.local_icon_index.close()
        if getattr(self, "pose_template_dialog", None) is not None:
            self.pose_template_dialog.close()
        self._cancel_local_icon_index()
        self._stop_pose_preview()
        self._skill_generation += 1
        if self._skill_worker is not None:
            self._skill_worker.cancel()
            self._skill_worker = None
        self.wardrobe_panel.flush_pending_clicks()
        self._flush_wardrobe_state()
        self._character = self.character_combo.itemData(index) if index >= 0 else None
        self._character_generation += 1
        generation = self._character_generation
        if self._character_worker is not None:
            self._character_worker.cancel()
            self._character_worker = None
        if self._background_worker is not None:
            self._background_worker.cancel()
            self._background_worker = None
        character_id = self._character_id()
        if self._source_preferences is not None and character_id:
            self._source_preferences = replace(self._source_preferences, last_character_id=character_id)
        if character_id in self._loaded_characters:
            self._character = self._loaded_characters[character_id]
        self._refresh_preload_queue()
        if self._character is not None and not value(self._character, "loaded", True) and hasattr(self.service, "ensure_character"):
            self._load_generation += 1
            self._catalog_generation += 1
            if self._load_worker is not None:
                self._load_worker.cancel()
            self._clear_clip()
            with QSignalBlocker(self.job_combo):
                self.job_combo.clear()
            self.job_combo.setEnabled(False)
            self.preview.set_message("正在準備此角色", "其他角色會在第一張畫面顯示後於背景預載。")
            worker = _ReadWorker(lambda progress: self.service.ensure_character(character_id, progress))
            self._character_worker = worker
            worker.signals.result.connect(lambda character: self._character_ready(generation, character))
            worker.signals.error.connect(lambda message: self._character_load_error(generation, message))
            self._start_worker(worker)
            return
        self._fill_character_jobs()

    def _fill_character_jobs(self) -> None:
        jobs = tuple(value(self._character, "jobs", ()))
        self.job_combo.setEnabled(bool(jobs))
        with QSignalBlocker(self.job_combo):
            self.job_combo.clear()
            for job in jobs:
                self.job_combo.addItem(str(value(job, "label", value(job, "id", "職業"))), job)
                self.job_combo.setItemData(self.job_combo.count() - 1, str(value(job, "label", "")), Qt.ItemDataRole.ToolTipRole)
            if jobs:
                self.job_combo.setCurrentIndex(0)
        if jobs:
            self._job_changed(0)
        else:
            self._job_changed(-1)

    def _job_changed(self, index: int) -> None:
        self._remember_skill_view()
        if getattr(self, "pose_template_panel", None) is not None:
            self.pose_template_panel.close()
        self.local_icon_index.close()
        self._cancel_local_icon_index()
        self._stop_pose_preview()
        self._skill_generation += 1
        if self._skill_worker is not None:
            self._skill_worker.cancel()
            self._skill_worker = None
        self.wardrobe_panel.flush_pending_clicks()
        self._flush_wardrobe_state()
        self._job = self.job_combo.itemData(index) if index >= 0 else None
        self._skill_learning_model = None
        self.skill_learning.set_identity(str(value(self._character, "label", "")), str(value(self._job, "label", "")))
        self.skill_learning.set_catalog({"nodes": (), "status": "正在準備目前職業的技能來源…"})
        all_actions = tuple(value(self._job, "actions", ()))
        actions = tuple(action for action in all_actions if str(value(action, "kind", "")) not in ("基礎動作演示", "來源動作")
                        and not (hasattr(self.service, "pose_library") and "圖片" in str(value(action, "kind", ""))))
        self._load_generation += 1
        if self._load_worker:
            self._load_worker.cancel()
        self.pause()
        self._clear_clip()
        with QSignalBlocker(self.action_list):
            self.action_list.clear()
            for action in actions:
                item = QListWidgetItem(self._action_text(action))
                item.setIcon(self._default_skill_icon())
                item.setData(Qt.ItemDataRole.UserRole, action)
                item.setToolTip(str(value(action, "detail", "")))
                if not value(action, "available", True):
                    item.setForeground(QColor("#8091a3"))
                self.action_list.addItem(item)
        image_resources = bool(actions) and all("圖片" in str(value(action, "kind", "")) for action in actions)
        self.actions_heading.setText(f"{'圖片資源' if image_resources else '技能 / 動作'} · {len(actions)}")
        self._load_character_resources()
        if hasattr(self.service, "ensure_character") and not self._first_frame_painted:
            self._skill_after_first_frame = True
        else:
            self._request_skill_catalog()
        self._filter_actions()
        if actions:
            if not hasattr(self.service, "basic_actions"):
                first = next((i for i, action in enumerate(actions) if value(action, "available", True)), 0)
                self.action_list.setCurrentRow(first)
            else:
                self.preview.set_message("選擇動作", "從基礎動作演示、系統技能、切片索引或我的動作開始。")
        else:
            self.preview.set_message("這個職業沒有可讀取的動作", "可改選其他角色或職業。")

    def _filter_actions(self, text: str = "") -> None:
        query = text.strip().casefold()
        for listing in (self.action_list, self.basic_action_list, self.my_action_list):
            for index in range(listing.count()):
                item = listing.item(index)
                action = item.data(Qt.ItemDataRole.UserRole)
                haystack = f"{item.text()} {value(action, 'detail', '')} {value(action, 'kind', '')}".casefold()
                hidden = (bool(query) and query not in haystack) or (
                    listing is self.action_list and not self._show_metadata_skills and self._metadata_only_action(action))
                item.setHidden(hidden)
        if self.action_list.count():
            visible = sum(not self.action_list.item(index).isHidden() for index in range(self.action_list.count()))
            self.actions_heading.setText(f"技能 · {visible}")

    def _action_changed(self, current: QListWidgetItem | None, previous: QListWidgetItem | None = None) -> None:
        if current is None or self._character is None or self._job is None:
            return
        action = current.data(Qt.ItemDataRole.UserRole)
        self.skill_learning.select_action(str(value(action, "id", "")))
        selected_node = next((node for node in value(self._skill_learning_model, "nodes", ())
                              if str(value(node, "action_id", value(node, "id", ""))) == str(value(action, "id", ""))), None)
        passive_metadata = (SkillLearningPanel._skill_type(selected_node)[0] == "passive"
                            and str(value(action, "playback_status", "")) == "metadata_only")
        source_kind = "basic" if str(value(action, "kind", "")) in ("基礎動作演示", "來源動作") else "system"
        if source_kind == "system":
            with QSignalBlocker(self.basic_action_list), QSignalBlocker(self.my_action_list):
                self.basic_action_list.setCurrentRow(-1)
                self.my_action_list.setCurrentRow(-1)
        if not value(action, "available", True):
            if value(action, "playback_status", "") == "recording_unsupported" and int(value(action, "source_count", 0)) > 0:
                self._request_clip(value(action, "id"), str(value(action, "label", "技能")), source_kind=source_kind)
                return
            self._load_generation += 1
            if self._load_worker:
                self._load_worker.cancel()
            self._clear_clip()
            self.clip_title.setText(str(value(action, "label", "動作")))
            self.clip_title.setToolTip(str(value(action, "label", "動作")))
            detail = str(value(action, "detail", "尚未找到對應資源。"))
            kind = str(value(action, "kind", ""))
            identity = f"{value(self._character, 'label', '')}  ›  {value(self._job, 'label', '')}"
            self.clip_subtitle.setText(identity + ("  ·  公開目錄，原生動畫未解析" if kind == "公開技能" else "  ·  尚無可播放序列"))
            self.mode_badge.setText("公開技能 · 無播放序列" if kind == "公開技能" else "無播放序列")
            self.mode_summary.setText("公開技能 · 無播放序列" if kind == "公開技能" else "尚無可播放序列")
            self.detail_title.setText("此技能尚無可播放序列" if "技能" in kind else "此項目尚無可播放序列")
            self.detail_summary.setText("尚未核實原始動作順序與時長。完整原文與來源可由「資料來源」查看。")
            self.viewer_stack.setCurrentWidget(self.detail_page)
            for control in (self.zoom_combo, self.pixel_button, self.checker_check, self.origin_check):
                control.setEnabled(False)
            self._show_notes((detail,))
            self.frame_readout.setText("沒有可播放的來源序列")
            self.timeline.set_empty_message("此項目沒有已核實的圖片順序或原始幀時長。")
            self.layer_hint.setText("此項目沒有已核實的可顯示圖層")
            source = next((line.partition("：")[2] for line in detail.splitlines() if line.startswith("來源：")), "")
            self.source_detail.setPlainText(source if source else "完整來源與原文請見下方說明。")
            self.source_detail.setToolTip(source)
            self.status_label.setText("公開技能資料可閱讀 · 原生技能編排與時長尚未解析" if kind == "公開技能" else "此項目目前沒有可播放的來源序列")
            if passive_metadata:
                self.clip_subtitle.setText(identity + "  ·  被動技能資料")
                self.mode_badge.setText("被動技能 · 資料")
                self.mode_summary.setText("被動技能 · 無獨立播放序列")
                self.detail_title.setText("被動技能資料與圖示")
                self.detail_summary.setText("目前來源沒有此被動技能的獨立動作序列。圖示與動作來源分別核對；圖示是否可用不會產生技能動畫。")
                self.frame_readout.setText("被動技能資料 · 目前無獨立播放序列")
                self.status_label.setText("被動技能可查看資料；本機圖示與既有快取的核對結果可在圖示提示查看。")
            self.wardrobe_panel.setEnabled(False)
            self.wardrobe_panel.summary.setText("此資源沒有可換裝的身體序列。")
            return
        self._request_clip(value(action, "id"), str(value(action, "label", "動作")), source_kind=source_kind)

    def _variant_changed(self, index: int) -> None:
        if index < 0 or self._character is None or self._job is None:
            return
        variant_id = self.sheet_combo.itemData(index)
        if variant_id and variant_id != value(self._clip, "selected_variant", ""):
            root = self._active_skill_root or (self._pending_skill_request[0] if self._pending_skill_request else None)
            self._request_clip(variant_id, self.sheet_combo.itemText(index), skill_root_id=root[-1] if root else None)

    def _main_variant_changed(self, index: int) -> None:
        if index >= 0:
            variant_id = self.variant_combo.itemData(index)
            if variant_id and variant_id != value(self._clip, "selected_variant", ""):
                root = self._active_skill_root or (self._pending_skill_request[0] if self._pending_skill_request else None)
                self._request_clip(variant_id, self.variant_combo.itemText(index), skill_root_id=root[-1] if root else None)

    def _request_clip(self, action_id: str, title: str, *, source_kind: str = "system", preserve_playback: bool = False,
                      skill_root_id: str | None = None) -> None:
        self._remember_skill_view()
        root = None
        if source_kind == "system":
            root = (self.root_path.text().strip(), self._character_id(), str(value(self._job, "id", "")),
                    str(skill_root_id or action_id))
            if skill_root_id is None:
                action_id = self._skill_last_variants.get(root, str(action_id))
        self._stop_pose_preview()
        self._load_generation += 1
        generation = self._load_generation
        if self._load_worker:
            self._load_worker.cancel()
        if not preserve_playback:
            self._clear_clip()
        self._source_kind = source_kind
        self._pending_skill_request = (root, str(action_id)) if root is not None else None
        self._loaded_action_id = str(action_id)
        self._source_ref = projects.SourceClipRef(self._character_id(), str(value(self._job, "id", "body")), str(action_id))
        self.clip_title.setText(title)
        self.clip_subtitle.setText(f"{value(self._character, 'label', '')}  ›  {value(self._job, 'label', '')}")
        self.mode_badge.setText("讀取中")
        self.mode_summary.setText("正在載入圖片…")
        if not preserve_playback:
            self.preview.set_message("正在載入圖片", "正在讀取所選資源，可繼續選擇其他項目。")
        self.status_label.setText(f"正在載入：{title}")
        character_id = value(self._character, "id")
        job_id = value(self._job, "id")
        outfit = None if self._uses_fixed_skill_outfit(source_kind) else deepcopy(self._outfit) or None
        def read(progress: Callable[..., None]) -> Any:
            if source_kind == "system" and outfit is None and hasattr(self.service, "skill_clip_cache_key"):
                key = self.service.skill_clip_cache_key(character_id, job_id, action_id)
                cached = self.service.get_cached_skill_clip(key) if key is not None else None
                if cached is not None:
                    return cached
            if hasattr(self.service, "wardrobe"):
                return self.service.load_clip(character_id, job_id, action_id, progress, outfit=outfit)
            return self.service.load_clip(character_id, job_id, action_id, progress)
        worker = _ReadWorker(read)
        self._load_worker = worker
        worker.signals.progress.connect(lambda message: self._load_progress(generation, message))
        worker.signals.result.connect(lambda clip: self._load_complete(generation, clip, preserve_playback))
        worker.signals.error.connect(lambda message: self._recording_outfit_error(generation, message)
                                     if preserve_playback else self._load_error(generation, message))
        self._start_worker(worker, f"{'套用時裝' if preserve_playback else '載入'}：{title}",
                           lambda: self._request_clip(action_id, title, source_kind=source_kind,
                                                       preserve_playback=preserve_playback, skill_root_id=skill_root_id))

    def _load_progress(self, generation: int, message: str) -> None:
        if not self._closed and generation == self._load_generation:
            self.status_label.setText(message)
            self.mode_summary.setText(message)

    def _load_complete(self, generation: int, clip: Any, preserve_playback: bool = False) -> None:
        if self._closed or generation != self._load_generation:
            return
        playback_view = self._capture_playback_view() if preserve_playback else None
        pending = self._pending_skill_request
        self.set_clip(clip, source_ref=self._source_ref)
        if pending is not None and self._source_kind == "system":
            root, route = pending
            key = getattr(clip, "_skill_cache_key", None)
            if key is None:
                # View state remains useful with providers without retained pixels.
                key = ("skill-view", *root[:3], str(value(clip, "selected_variant", "") or route))
            self._active_skill_key, self._active_skill_root, self._active_skill_route = key, root, route
            self._skill_last_variants[root] = route
            if playback_view is None:
                playback_view = self._skill_views.get(key)
        if playback_view is not None:
            self._restore_playback_view(playback_view)
        else:
            self._maybe_auto_play()

    def set_clip(self, clip: Any, *, local_action: Any = None, source_ref: Any = None) -> None:
        """Display an actual service clip. Also useful for inspecting parser output directly."""
        self._remember_skill_view()
        self.pause()
        self._local_action = local_action
        self._source_ref = source_ref
        self._clip = clip
        self._sync_active_skill_clips()
        self._configure_wardrobe_for_clip()
        self._frames = tuple(value(clip, "frames", ()))
        preview_ms = max(1, int(value(clip, "preview_frame_ms", 100)))
        self._preview_only = value(clip, "timing_source", "source") not in ("source", "authored", "user") or any(value(frame, "duration_ms") is None for frame in self._frames)
        self._sequence_source = value(clip, "sequence_source", "animation_script")
        self._image_sheet = self._sequence_source in ("image_sheet", "candidate_image_sheet")
        self._image_slice = self._sequence_source == "image_slice"
        self._client_replay = self._sequence_source == "client_replay"
        with QSignalBlocker(self.scene_check), QSignalBlocker(self.effects_check):
            if self._client_replay:
                self.scene_check.setChecked(False)
                self.effects_check.setChecked(self._replay_effects_checked)
            else:
                self.effects_check.setChecked(self._static_effects_checked)
        if self._pose_frozen_table_id is not None and (
                value(clip, "source_viewport") is not None
                or str(value(clip, "body_sheet_id", "")) != self._pose_frozen_table_id):
            self._pose_frozen_table_id = None
            self.preview.set_zoom(None)
        self._converted_ticks = self._client_replay and self._preview_only and any(
            value(frame, "preview_duration_ms") is not None for frame in self._frames)
        self._durations = [display_duration_ms(frame, preview_ms) for frame in self._frames]
        self._starts = []
        total = 0
        for duration in self._durations:
            self._starts.append(total)
            total += duration
        self._total_ms = total
        self._position_ms = 0
        self._frame_index = 0
        if not self.preview.has_manual_view:
            with QSignalBlocker(self.zoom_combo):
                self.zoom_combo.setCurrentIndex(0)
            self.preview.set_zoom(None)
        self.clip_title.setText("準備檢視資源")
        self.clip_title.setToolTip("")
        self.clip_subtitle.setText("從左側選擇要查看的資源")
        self.resource_detail.clear()
        self.viewer_stack.setCurrentWidget(self.preview)
        for control in (self.zoom_combo, self.pixel_button, self.checker_check, self.origin_check):
            control.setEnabled(True)
        variants = tuple(value(clip, "variants", ()))
        with QSignalBlocker(self.sheet_combo), QSignalBlocker(self.variant_combo):
            self.sheet_combo.clear()
            self.variant_combo.clear()
            for variant in variants:
                label = str(value(variant, "label", value(variant, "id", "來源")))
                status = PLAYBACK_LABELS.get(str(value(variant, "status", "")), "")
                if not status:
                    status = {"recording": "錄製", "animation": "動畫", "image_candidate": "候選貼圖"}.get(str(value(variant, "kind", "")), "")
                text = label + (f" · {status}" if status else "")
                self.sheet_combo.addItem(text, value(variant, "id"))
                self.variant_combo.addItem(text, value(variant, "id"))
                self.variant_combo.setItemData(self.variant_combo.count() - 1,
                    str(value(variant, "detail", label)), Qt.ItemDataRole.ToolTipRole)
            selected_id = value(clip, "selected_variant", "")
            selected_index = self.sheet_combo.findData(selected_id)
            self.sheet_combo.setCurrentIndex(max(0, selected_index))
            self.variant_combo.setCurrentIndex(max(0, selected_index))
        self.sheet_selector.setVisible(bool(variants))
        self.variant_label.setVisible(bool(variants))
        self.variant_combo.setVisible(bool(variants))
        self.clip_title.setText(str(value(clip, "label", "圖片檢視")))
        self.clip_title.setToolTip(str(value(clip, "label", "圖片檢視")))
        if local_action is not None:
            badge, summary = "本機動作", "我的動作 · 本機自訂時間"
        elif self._sequence_source == "visual_template":
            badge, summary = "基礎動作演示", "已核對姿勢模板 · 預覽節奏，原始時長未知"
        elif self._image_slice:
            badge, summary = "單張切片 · 選圖", "全部動作切片 · 單張索引檢視"
        elif self._sequence_source == "candidate_image_sheet":
            badge, summary = "候選圖片表", "候選圖片表 · 原時長未知"
        elif self._image_sheet:
            badge, summary = "圖片表瀏覽", "圖片表預覽 · 原時長未知"
        elif self._client_replay:
            badge = "客戶端錄製"
            summary = "技能回放預覽 · 時間刻度待核實" if self._preview_only else "回放錄製時長"
            if any(layer_kind(layer) == "effects" for frame in self._frames for layer in value(frame, "layers", ())):
                summary += " · 特效近似"
        else:
            badge = "預覽節奏" if self._preview_only else "來源動畫"
            summary = "預覽節奏 · 原時長未知" if self._preview_only else "來源動畫 · 原始時長"
        self.mode_badge.setText(badge)
        self.mode_summary.setText(summary)
        self.mode_summary.setToolTip(summary)
        self.timeline_title.setText("我的動作" if local_action is not None else ("選中切片" if self._image_slice else ("圖片預覽段" if self._image_sheet else ("姿勢段（錄製觀測）" if self._client_replay else "來源幀"))))
        mode_text = f"本機自訂 {total:,} ms" if local_action is not None else ("原始動作時長未知" if self._preview_only else (
            f"回放錄製時長 {total:,} ms" if self._client_replay else f"來源序列 {total:,} ms")
        )
        identity = "  ›  ".join(str(value(part, "label", "")) for part in (self._character, self._job) if part is not None)
        count_label = "本機段" if local_action is not None else ("錄製幀" if self._client_replay else ("張圖片" if self._image_sheet else "幀"))
        self.clip_subtitle.setText(f"{identity + '  ·  ' if identity else ''}{len(self._frames)} {count_label}  ·  {mode_text}")
        notes = [str(note) for note in value(clip, "notes", ())]
        if self._image_sheet or self._preview_only:
            if self._converted_ticks:
                disclaimer = "預覽假設 1 tick = 1 ms；相鄰 tick 差僅供預覽換算，並非原生毫秒或 ANI 作者的原始姿勢延遲。"
            else:
                disclaimer = f"{'圖片表瀏覽／' if self._image_sheet else ''}預覽節奏 {preview_ms} ms，非原始動作時長。"
            if self._image_sheet:
                disclaimer += " 圖片表順序不代表技能動作順序。"
                if self._sequence_source == "candidate_image_sheet":
                    disclaimer = "候選圖片表尚未核實技能對應。" + disclaimer
                # The service includes its own timing explanation. Keep one
                # prominent warning so other source limitations remain visible.
                notes = [note for note in notes if not (
                    "圖片表瀏覽" in note and "原始動作時長" in note and "預覽節奏" in note)]
                outfit_notes = [note for note in notes if "服裝" in note and "未解析" in note]
                notes = outfit_notes + [note for note in notes if note not in outfit_notes]
            notes.insert(0, disclaimer)
        if self._client_replay:
            notes.insert(1, "檢視設定可切換修正預覽與原始 RGBA。修正包含 Screen 發光近似、已核對發光外觀及有像素摘要限制的局部拼合；不是原生混合／繪製列舉的完整還原。來源像素、取樣與座標保持不變，深色背景便於觀察。")
            notes.append("角色研究預設隱藏 scene/interface 場景圖層。「顯示場景」可還原完整來源視野；關閉時依整段角色、服裝與可見特效固定取框，不逐幀重新置中，來源座標與 clip 保留。")
            notes.append("姿勢段（錄製觀測）僅把連續相同的身體圖片身份集合合併導覽，忽略 tick、位置、縮放與 RGBA；不是作者 ANI 關鍵幀。原始取樣、移動與特效全部保留，播放仍照原序列；無身體圖的區間獨立標示（例如 Climax 的部分特效演出區間），不延用前姿勢；0 時長取樣保留獨立關鍵點。")
            notes.extend(str(note) for note in value(clip, "outfit_diagnostics", ()))
        elif local_action is not None:
            notes.append("此動作的段落與時間保存在本機工程中；修改不會寫入遊戲檔案、來源 ANI 或系統錄製。")
        elif self._sequence_source == "visual_template":
            notes.append("這是按真實圖片表與核對過的姿勢索引組成的基礎演示；顯示節奏不代表原生 ANI DELAY。")
        elif not self._image_sheet and not self._image_slice:
            notes.append("時間軌將每個來源動畫幀獨立呈現為一段，沿用已知 DELAY，不合併或修改來源時長。")
        if self._frames and not total:
            notes.insert(0, "所有幀的預覽換算皆為 0，請使用逐幀檢視。" if self._preview_only else
                         "所有來源幀時長皆為 0 ms，請使用逐幀檢視。")
        source_viewport = value(clip, "source_viewport")
        if source_viewport is not None:
            notes.append(f"來源提供的共用外框（left, top, right, bottom）：{tuple(source_viewport)}；預覽以固定外框裁切，原始圖層座標保留。")
        self._show_notes(notes)
        if local_action is not None:
            view_context = ("local", self._character_id(), local_action.id)
        elif self._sequence_source in ("image_slice", "visual_template") and value(clip, "body_sheet_id", ""):
            view_context = ("body", self._character_id(), str(value(clip, "body_sheet_id", "")))
        else:
            view_context = ("source", self._character_id(), str(value(clip, "selected_variant", ""))
                            or str(value(source_ref, "action_id", "")) or str(value(clip, "label", "")))
        view_context = (str(value(self._source_preferences, "source_key", "")), *view_context)
        self.preview.set_clip(self._frames, source_viewport=source_viewport, focus_visible=self._client_replay,
                              focus_character=True, view_context=view_context)
        if not self.preview.has_pixels:
            if self._client_replay and not self._frames:
                self.preview.set_message("此錄製暫未支援", "沒有產生猜測幀；可切換上方來源，或在資料來源查看格式診斷。", clear=False)
                self.mode_badge.setText("錄製未支援")
                self.mode_summary.setText("此來源未通過目前格式檢查")
            elif self._sequence_source == "metadata_only":
                self.preview.set_message("此技能只有資料說明", "尚無已核實的播放序列，可在資料來源查看完整說明。", clear=False)
                self.mode_badge.setText("資料說明")
                self.mode_summary.setText("尚無可播放來源")
            else:
                self.preview.set_message("尚未找到可顯示的貼圖", "這份資源沒有可顯示的像素資料。可參考上方說明，或改選其他項目。", clear=False)
        with QSignalBlocker(self.timeline_zoom):
            self.timeline_zoom.setValue(100)
        self.timeline.set_editable(local_action is not None)
        self.timeline.set_clip(self._frames, preview_only=self._preview_only,
                               preview_frame_ms=preview_ms, image_sheet=self._image_sheet,
                               frame_label="錄製幀" if self._client_replay else None,
                               recorded=self._client_replay)
        available = {layer_kind(layer) for frame in self._frames for layer in value(frame, "layers", ()) if value(layer, "image") is not None}
        self.clothes_check.setEnabled("clothes" in available)
        self.effects_check.setEnabled("effects" in available)
        self.scene_check.setEnabled(bool(available & {"scene", "interface"}))
        self.clothes_check.setToolTip("切換服裝圖層" if "clothes" in available else "此資源沒有獨立服裝圖層")
        self.effects_check.setToolTip("切換技能貼圖圖層" if "effects" in available else "此資源沒有獨立技能貼圖圖層")
        names = {"body": "身體", "clothes": "服裝", "effects": "技能貼圖"}
        available_names = [names[kind] for kind in names if kind in available]
        if available & {"scene", "interface"}:
            available_names.append("場景")
        self.layer_hint.setText("可用：" + "、".join(available_names) if available_names else "未找到可顯示圖層")
        self._layers_changed()
        paths = tuple(value(clip, "source_paths", ()))
        self.source_detail.setPlainText("\n".join(str(path) for path in paths) if paths else "這份資源未提供來源路徑。")
        self.source_detail.setToolTip("\n".join(str(path) for path in paths))
        self._set_transport_enabled(bool(self._frames))
        self.play_button.setEnabled(bool(total) and not self._image_slice and self._sequence_source not in ("candidate_image_sheet", "metadata_only"))
        self._update_position(reveal=True, frame_index=0)
        if not self._frames:
            self.frame_readout.setText("尚無本機段落" if local_action is not None else "尚無可顯示圖片")
            self.frame_readout.setToolTip("")
            self.time_label.setText("0 / 0 ms")
            self.current_frame_info.clear()
            self.current_frame_info.hide()
        self._selection_changed(self.timeline.selected_segment_indices)
        initial_sample = int(value(clip, "initial_sample_index", 0))
        if 0 < initial_sample < len(self._frames):
            self.select_frame(initial_sample)
        timing_status = "使用本機自訂持續時間" if local_action is not None else ("預覽節奏，不含原始動作時長" if self._preview_only else (
            "使用回放錄製時長" if self._client_replay else "使用來源時長播放")
        )
        self.status_label.setText(f"已載入 {len(self._frames)} 張圖片 · {timing_status}")

    def _load_error(self, generation: int, message: str) -> None:
        if self._closed or generation != self._load_generation:
            return
        self.mode_badge.setText("無法載入")
        self.mode_summary.setText("資源無法載入 · 可查看資料來源")
        self.status_label.setText("這個資源無法載入 · 可選擇其他項目")
        self.preview.set_message("無法顯示此資源", message)
        self._show_notes((message,))

    def _show_notes(self, notes: Any) -> None:
        items = [str(note) for note in notes if str(note).strip()]
        text = "\n".join(items)
        self.resource_detail.setPlainText(text)
        self.source_button.setToolTip("檢視資料夾、圖片表選擇、完整來源與限制。")

    def _clear_clip(self) -> None:
        self._remember_skill_view()
        self._local_source_clip = None
        self.pause()
        self._local_action = None
        self._slice_target = None
        self._source_ref = None
        self._source_kind = "system"
        self._loaded_action_id = ""
        self._clip = None
        self._pending_skill_request = None
        self._sync_active_skill_clips()
        self._frames = ()
        self._durations = []
        self._starts = []
        self._total_ms = 0
        self._position_ms = 0
        self._frame_index = 0
        self.clip_title.setText("準備檢視資源")
        self.clip_title.setToolTip("")
        self.clip_subtitle.setText("從左側選擇要查看的資源")
        self.resource_detail.clear()
        self.viewer_stack.setCurrentWidget(self.preview)
        for control in (self.zoom_combo, self.pixel_button, self.checker_check, self.origin_check):
            control.setEnabled(True)
        with QSignalBlocker(self.sheet_combo):
            self.sheet_combo.clear()
        self.sheet_selector.hide()
        self.variant_label.hide()
        self.variant_combo.hide()
        self.timeline.set_editable(False)
        self.timeline.set_clip(())
        self.timeline.set_empty_message("選擇動作後，這裡會顯示圖片與圖層。")
        self.timeline_title.setText("時間軸")
        self.preview.set_message("選擇動作", "從基礎動作、技能、切片索引或我的動作開始。")
        self.mode_badge.setText("尚未載入")
        self.mode_summary.setText("尚未選取資源")
        self.frame_readout.setText("尚未選取圖片")
        self.frame_readout.setToolTip("")
        self.time_label.setText("— / — ms")
        self.time_label.setToolTip("")
        self.current_frame_info.clear()
        self.current_frame_info.hide()
        self.source_detail.clear()
        self.source_detail.setToolTip("")
        self.clothes_check.setEnabled(False)
        self.effects_check.setEnabled(False)
        self.scene_check.setEnabled(False)
        self.layer_hint.setText("載入後顯示實際可用圖層")
        self._show_notes(())
        self._set_transport_enabled(False)

    def _set_transport_enabled(self, enabled: bool) -> None:
        for widget in (self.home_button, self.previous_button, self.play_button, self.next_button,
                       self.end_button, self.loop_check, self.speed_combo, self.timeline_zoom):
            widget.setEnabled(enabled)

    def _layers_changed(self, *args: Any) -> None:
        clothes, effects = self.clothes_check.isChecked(), self.effects_check.isChecked()
        if self._clip is not None:
            if getattr(self, "_client_replay", False):
                self._replay_effects_checked = effects
            else:
                self._static_effects_checked = effects
        self.preview.set_layers(clothes, effects, self.scene_check.isChecked())
        self.timeline.set_layer_visibility(clothes, effects)

    def _speed_changed(self, *args: Any) -> None:
        if self._playing:
            self._tick()
        self._speed = float(self.speed_combo.currentData() or 1.)

    def toggle_playback(self) -> None:
        if not self._frames:
            return
        if self._playing:
            self.pause()
        else:
            self.play()

    def play(self) -> None:
        if (not self._frames or self._total_ms <= 0 or getattr(self, "_image_slice", False)
                or value(self._clip, "sequence_source", "") in ("candidate_image_sheet", "metadata_only")):
            return
        if self._position_ms >= self._total_ms:
            self._position_ms = 0
        self._playing = True
        self._last_tick = time.monotonic()
        self.play_button.setText("暫停")
        self.play_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPause))
        self._timer.start()

    def pause(self) -> None:
        self._playing = False
        self._timer.stop()
        if hasattr(self, "play_button"):
            self.play_button.setText("播放")
            self.play_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))

    def _tick(self) -> None:
        if not self._playing or not self._total_ms:
            return
        now = time.monotonic()
        self._position_ms += max(0, now - self._last_tick) * 1000 * self._speed
        self._last_tick = now
        if self._position_ms >= self._total_ms:
            if self.loop_check.isChecked():
                self._position_ms %= self._total_ms
            else:
                self._position_ms = float(self._total_ms)
                self.pause()
        self._update_position(reveal=True)

    def select_frame(self, index: int, *, keep_selection: bool = False) -> None:
        if not self._frames:
            return
        self.pause()
        index = max(0, min(index, len(self._frames) - 1))
        self._position_ms = float(self._starts[index])
        self._update_position(reveal=True, frame_index=index)
        if not keep_selection:
            segment_index = self.timeline.selected_segment_index
            self.timeline.set_selection((segment_index,), anchor=segment_index, explicit=False)

    def step_frame(self, delta: int) -> None:
        self.select_frame(self._frame_index + delta)

    def step_key(self, delta: int) -> None:
        segments = self.timeline.segments
        if not segments:
            return
        index = max(0, min(len(segments) - 1, self.timeline.selected_segment_index + delta))
        self.select_frame(segments[index].first_sample)

    def seek_time(self, time_ms: float) -> None:
        if not self._frames:
            return
        self.pause()
        self._position_ms = max(0., min(float(self._total_ms), float(time_ms)))
        self._update_position(reveal=False)
        segment_index = self.timeline.selected_segment_index
        self.timeline.set_selection((segment_index,), anchor=segment_index, explicit=False)

    def _update_position(self, *, reveal: bool = False, frame_index: int | None = None) -> None:
        if not self._frames:
            return
        self._frame_index = frame_index if frame_index is not None else min(len(self._frames) - 1, max(0, bisect_right(self._starts, self._position_ms) - 1))
        within = min(self._durations[self._frame_index], max(0, self._position_ms - self._starts[self._frame_index]))
        self.preview.set_frame(self._frame_index)
        self.timeline.set_position(self._frame_index, within, reveal=reveal)
        frame = self._frames[self._frame_index]
        source = value(frame, "source_index", self._frame_index)
        image_index = value(frame, "image_index")
        raw_ms = value(frame, "duration_ms")
        source_tick = value(frame, "source_tick")
        timing = f"預覽 {self._durations[self._frame_index]} ms{'*' if self._converted_ticks else ''}" if self._preview_only or raw_ms is None else f"{raw_ms} ms"
        image_label = f"  ·  IMG #{image_index}" if image_index is not None and not self._image_sheet else ""
        local = self._local_action is not None
        frame_name = "段" if local else ("圖片" if self._image_sheet else ("錄製幀" if self._client_replay else "幀"))
        source_index_label = "" if self._client_replay else f"  ·  {'本機段' if local else ('表內索引' if self._image_sheet else '來源幀')} #{source}"
        readout = f"{frame_name} {self._frame_index + 1} / {len(self._frames)}{source_index_label}{image_label}  ·  {timing}"
        self.frame_readout.setText(readout)
        source_label = "本機段索引" if local else ("圖片表索引" if self._image_sheet else ("來源錄製幀號" if self._client_replay else "來源 ANI 幀號"))
        details = [f"{source_label}：{source}"]
        if image_index is not None:
            details.append(f"主圖 IMG 索引：{image_index}")
        if source_tick is not None:
            details.append(f"原始 tick：{source_tick}")
        if self._converted_ticks:
            details.append(f"此幀預覽換算：{self._durations[self._frame_index]} ms*；假設 1 tick = 1 ms，非原生姿勢延遲。")
        authored_index = int(value(frame, "local_segment_index", self._frame_index) if value(frame, "local_segment_index") is not None else self._frame_index)
        if local and authored_index < len(self._local_action.segments):
            authored = self._local_action.segments[authored_index]
            if authored.source_ref is not None:
                original = "未知" if authored.source_duration_ms is None else f"{authored.source_duration_ms} ms"
                details.append(f"原系統來源：{authored.source_ref.action_id}；樣本 {authored.source_first_sample}–{authored.source_last_sample}；原始持續時間 {original}。")
            details.append(f"本機持續時間來源：{authored.duration_origin}；原系統與遊戲檔案未變更。")
        segment_info = self.timeline.segment_info()
        details.extend(line for line in segment_info if line)
        for layer in value(frame, "layers", ()):
            layer_source = value(layer, "source", "")
            if layer_source:
                details.append(f"{value(layer, 'name', layer_kind(layer))}：{layer_source}")
        self.frame_readout.setToolTip("\n".join(details))
        self.current_frame_info.setText("\n".join((readout + (f"  ·  原始 tick {source_tick}" if source_tick is not None else ""), *segment_info)))
        self.current_frame_info.setToolTip("\n".join(details))
        self.current_frame_info.show()
        self.time_label.setText(f"{'預覽 ' if self._preview_only else ''}{int(self._position_ms):,} / {self._total_ms:,} ms{'*' if self._converted_ticks else ''}")
        self.time_label.setToolTip("* 預覽假設 1 tick = 1 ms，尚未核實原生時間刻度。" if self._converted_ticks else "")

    def closeEvent(self, event: Any) -> None:
        self._remember_skill_view()
        if getattr(self, "pose_template_panel", None) is not None:
            self.pose_template_panel.close()
        self._stop_pose_preview()
        self.settings.setValue("layout/actionPoseHorizontalWidths", self.action_pose_splitter.sizes())
        self.view_controls.close()
        if getattr(self, "runtime_settings", None) is not None:
            self.runtime_settings.close()
        self.skill_learning.close()
        self.local_icon_index.close()
        self._cancel_local_icon_index()
        self.wardrobe_panel.preset_gallery.close()
        self.wardrobe_panel.flush_pending_clicks()
        self._flush_wardrobe_state()
        self.wardrobe_picker.close()
        if self.pose_browser._expanded_dialog is not None:
            self.pose_browser._expanded_dialog.close()
        self._closed = True
        self._loading_timer.stop()
        self._runtime_budget_timer.stop()
        try:
            QApplication.instance().focusChanged.disconnect(self._focus_changed)
        except (RuntimeError, TypeError):
            pass
        self.pause()
        if hasattr(self.service, "set_active_skill_clips"):
            self.service.set_active_skill_clips(())
        for worker in tuple(self._workers.values()):
            worker.cancel()
        super().closeEvent(event)
