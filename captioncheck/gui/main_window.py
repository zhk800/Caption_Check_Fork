from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QTimer, Qt, QUrl
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QHeaderView,
    QSplitter,
    QSpinBox,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import AppConfig
from ..dataset import DatasetItem, iter_dataset_items
from ..external_editor import open_path_in_editor
from ..json_io import read_json, write_json_atomic


class MainWindow(QMainWindow):
    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config
        self._items = iter_dataset_items(config.data_root)
        self._item_by_dir: dict[Path, DatasetItem] = {
            item.dir_path.resolve(): item for item in self._items
        }
        self._event_node_by_dir: dict[Path, QTreeWidgetItem] = {}
        self._review_indicator_by_dir: dict[Path, QCheckBox] = {}

        self._current_item: DatasetItem | None = None
        self._fps = 10.0
        self._total_frames = 0
        self._suppress_seek = False
        self._slider_dragging = False
        self._step_hold_left = False
        self._step_hold_right = False
        self._step_in_progress = False
        self._step_target_frame: int | None = None
        self._current_long_caption: dict[str, Any] | None = None
        self._current_spans: list[dict[str, Any]] = []
        self._active_span_row: int | None = None
        self._updating_span_table = False
        self._current_translations: dict[int, str] = {}
        self._current_translation_raw: Any | None = None
        self._current_translation_path: Path | None = None
        self._span_index_by_start: dict[int, int] = {}

        self.setWindowTitle("CaptionCheck")
        self.resize(1200, 800)

        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["Sport/Event", "Reviewed"])
        header = self._tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self._tree.setColumnWidth(1, 68)
        self._tree.setMinimumSize(0, 0)
        self._tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        self._populate_tree()

        self._video_widget = QVideoWidget()
        self._video_widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._video_widget.setMinimumSize(0, 0)
        self._player = QMediaPlayer(self)
        if hasattr(self._player, "setNotifyInterval"):
            self._player.setNotifyInterval(5)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.setVideoOutput(self._video_widget)
        self._player.positionChanged.connect(self._on_position_changed)
        self._step_poll_timer = QTimer(self)
        self._step_poll_timer.setInterval(10)
        self._step_poll_timer.timeout.connect(self._on_step_tick)

        self._play_button = QPushButton("Play")
        self._play_button.clicked.connect(self._toggle_play)

        self._speed_combo = QComboBox()
        for rate in [0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 8.0]:
            self._speed_combo.addItem(f"{rate:g}x", rate)
        self._speed_combo.setCurrentIndex(2)
        self._speed_combo.currentIndexChanged.connect(self._on_speed_changed)

        self._frame_slider = QSlider(Qt.Orientation.Horizontal)
        self._frame_slider.setSingleStep(1)
        self._frame_slider.setPageStep(10)
        self._frame_slider.sliderPressed.connect(self._on_slider_pressed)
        self._frame_slider.sliderReleased.connect(self._on_slider_released)
        self._frame_slider.sliderMoved.connect(self._on_slider_moved)

        self._frame_info = QLabel("Frame: - / -")

        self._reviewed_checkbox = QCheckBox("Reviewed")
        self._reviewed_checkbox.stateChanged.connect(self._on_reviewed_changed)

        self._frame_jump = QSpinBox()
        self._frame_jump.setRange(0, 0)
        self._frame_jump.setSingleStep(1)
        self._frame_jump.setKeyboardTracking(False)
        self._frame_jump.setMinimumSize(0, 0)
        self._frame_jump.lineEdit().returnPressed.connect(self._jump_to_spinbox_frame)

        self._jump_button = QPushButton("Jump")
        self._jump_button.clicked.connect(self._jump_to_spinbox_frame)

        self._open_json_button = QPushButton("Open JSON")
        self._open_json_button.clicked.connect(self._open_current_json)

        self._subtitle_label = QLabel("Current subtitle will appear here.")
        self._subtitle_label.setWordWrap(True)
        self._subtitle_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._subtitle_label.setMinimumHeight(60)
        self._subtitle_translation_label = QLabel("Translation will appear here.")
        self._subtitle_translation_label.setWordWrap(True)
        self._subtitle_translation_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        self._subtitle_translation_label.setMinimumHeight(40)

        self._span_table = QTableWidget(0, 4)
        self._span_table.setHorizontalHeaderLabels(["Start", "End", "Chunk", "Caption"])
        self._span_table.verticalHeader().setVisible(False)
        self._span_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._span_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._span_table.setWordWrap(True)
        self._span_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._span_table.itemChanged.connect(self._on_span_item_changed)
        self._span_table.cellDoubleClicked.connect(self._on_span_cell_double_clicked)
        span_header = self._span_table.horizontalHeader()
        span_header.setStretchLastSection(True)
        span_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        span_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        span_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        controls = QHBoxLayout()
        controls.addWidget(self._play_button)
        controls.addWidget(QLabel("Speed:"))
        controls.addWidget(self._speed_combo)
        controls.addSpacing(12)
        controls.addWidget(QLabel("Frame:"))
        controls.addWidget(self._frame_jump)
        controls.addWidget(self._jump_button)
        controls.addStretch(1)
        controls.addWidget(self._frame_info)
        controls.addWidget(self._reviewed_checkbox)
        controls.addWidget(self._open_json_button)

        bottom_widget = QWidget()
        bottom_widget.setMinimumSize(0, 0)
        bottom_layout = QVBoxLayout()
        bottom_layout.addWidget(self._subtitle_label)
        bottom_layout.addWidget(self._subtitle_translation_label)
        bottom_layout.addWidget(self._frame_slider)
        bottom_layout.addLayout(controls)
        bottom_widget.setLayout(bottom_layout)

        bottom_splitter = QSplitter(Qt.Orientation.Vertical)
        bottom_splitter.setMinimumSize(0, 0)
        bottom_splitter.addWidget(bottom_widget)
        bottom_splitter.addWidget(self._span_table)
        bottom_splitter.setStretchFactor(0, 0)
        bottom_splitter.setStretchFactor(1, 1)

        right_splitter = QSplitter(Qt.Orientation.Vertical)
        right_splitter.setMinimumSize(0, 0)
        right_splitter.addWidget(self._video_widget)
        right_splitter.addWidget(bottom_splitter)
        right_splitter.setStretchFactor(0, 2)
        right_splitter.setStretchFactor(1, 1)

        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        main_splitter.setMinimumSize(0, 0)
        main_splitter.addWidget(self._tree)
        main_splitter.addWidget(right_splitter)
        main_splitter.setStretchFactor(0, 0)
        main_splitter.setStretchFactor(1, 1)
        self.setCentralWidget(main_splitter)

        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self._toggle_play)
        QShortcut(QKeySequence(Qt.Key.Key_Up), self, activated=lambda: self._step_speed(1))
        QShortcut(QKeySequence(Qt.Key.Key_Down), self, activated=lambda: self._step_speed(-1))

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        if self._items:
            self._select_first_item()

    def eventFilter(self, watched: object, event: object) -> bool:  # noqa: N802
        if isinstance(event, QEvent) and event.type() == QEvent.Type.MouseButtonPress:
            if self._frame_jump.hasFocus() or self._frame_jump.lineEdit().hasFocus():
                global_pos = None
                if hasattr(event, "globalPosition"):
                    global_pos = event.globalPosition().toPoint()
                elif hasattr(event, "globalPos"):
                    global_pos = event.globalPos()
                if global_pos is not None:
                    local_pos = self._frame_jump.mapFromGlobal(global_pos)
                    if not self._frame_jump.rect().contains(local_pos):
                        self._frame_jump.clearFocus()
        if isinstance(event, QKeyEvent):
            if not self.isActiveWindow():
                return super().eventFilter(watched, event)
            if self._frame_jump.hasFocus() or self._frame_jump.lineEdit().hasFocus():
                return super().eventFilter(watched, event)
            if self._text_input_has_focus():
                return super().eventFilter(watched, event)

            if event.type() == QEvent.Type.KeyPress:
                if event.key() == Qt.Key.Key_Left:
                    if not event.isAutoRepeat():
                        self._step_hold_left = True
                        self._maybe_start_step()
                    return True
                if event.key() == Qt.Key.Key_Right:
                    if not event.isAutoRepeat():
                        self._step_hold_right = True
                        self._maybe_start_step()
                    return True
                if event.key() == Qt.Key.Key_M:
                    if not event.isAutoRepeat():
                        self._merge_selected_spans()
                    return True

            if event.type() == QEvent.Type.KeyRelease:
                if event.key() == Qt.Key.Key_Left:
                    if not event.isAutoRepeat():
                        self._step_hold_left = False
                    return True
                if event.key() == Qt.Key.Key_Right:
                    if not event.isAutoRepeat():
                        self._step_hold_right = False
                    return True
        return False

    def _text_input_has_focus(self) -> bool:
        focus_widget = QApplication.focusWidget()
        if focus_widget is None:
            return False
        frame_jump_editor = self._frame_jump.lineEdit()
        if focus_widget is frame_jump_editor:
            return False
        if isinstance(focus_widget, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return True
        if focus_widget is self._span_table:
            return self._span_table.state() == QAbstractItemView.State.EditingState
        if self._span_table.isAncestorOf(focus_widget):
            return self._span_table.state() == QAbstractItemView.State.EditingState
        return False

    def _populate_tree(self) -> None:
        sport_nodes: dict[str, QTreeWidgetItem] = {}
        self._event_node_by_dir = {}
        self._review_indicator_by_dir = {}
        for item in self._items:
            sport_node = sport_nodes.get(item.sport)
            if sport_node is None:
                sport_node = QTreeWidgetItem([item.sport, ""])
                sport_nodes[item.sport] = sport_node
                self._tree.addTopLevelItem(sport_node)

            event_node = QTreeWidgetItem([item.event, ""])
            event_node.setData(0, Qt.ItemDataRole.UserRole, str(item.dir_path.resolve()))
            reviewed = False
            try:
                long_caption = read_json(item.long_caption_path)
                reviewed = bool(long_caption.get("reviewed", False))
            except Exception:
                reviewed = False
            reviewed_indicator = QCheckBox()
            reviewed_indicator.setChecked(reviewed)
            reviewed_indicator.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            reviewed_indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            reviewed_indicator.setTristate(False)

            sport_node.addChild(event_node)

            indicator_container = QWidget()
            indicator_container.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            indicator_container.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
            indicator_layout = QHBoxLayout(indicator_container)
            indicator_layout.setContentsMargins(0, 0, 0, 0)
            indicator_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            indicator_layout.addWidget(reviewed_indicator)
            self._tree.setItemWidget(event_node, 1, indicator_container)
            self._event_node_by_dir[item.dir_path.resolve()] = event_node
            self._review_indicator_by_dir[item.dir_path.resolve()] = reviewed_indicator

        for sport_node in sport_nodes.values():
            sport_node.setExpanded(True)

    def _select_first_item(self) -> None:
        top = self._tree.topLevelItem(0)
        if top is None or top.childCount() == 0:
            return
        self._tree.setCurrentItem(top.child(0))

    def _on_tree_selection_changed(self) -> None:
        node = self._tree.currentItem()
        if node is None or node.parent() is None:
            return
        dir_str = node.data(0, Qt.ItemDataRole.UserRole)
        if not dir_str:
            return
        item = self._item_by_dir.get(Path(str(dir_str)))
        if item is None:
            return
        self._load_item(item)
        self._video_widget.setFocus()

    def _load_item(self, item: DatasetItem) -> None:
        if self._current_item and self._current_item.dir_path.resolve() == item.dir_path.resolve():
            return

        self._player.pause()
        self._play_button.setText("Play")
        self._current_item = item
        self._current_long_caption = None
        self._current_spans = []
        self._active_span_row = None
        self._current_translations = {}
        self._current_translation_raw = None
        self._current_translation_path = None

        long_caption = read_json(item.long_caption_path)
        self._current_long_caption = long_caption
        spans = long_caption.get("spans")
        if not isinstance(spans, list):
            spans = []
            long_caption["spans"] = spans
        self._current_spans = spans
        self._rebuild_span_index_lookup()
        info = long_caption.get("info") or {}
        self._fps = float(info.get("fps") or 10.0)
        self._total_frames = int(info.get("total_frames") or 0)
        self._load_translations_for_item(item)

        reviewed = bool(long_caption.get("reviewed", False))
        self._reviewed_checkbox.blockSignals(True)
        self._reviewed_checkbox.setChecked(reviewed)
        self._reviewed_checkbox.blockSignals(False)
        self._set_tree_reviewed_state(item.dir_path.resolve(), reviewed)

        if self._total_frames > 0:
            self._frame_slider.setRange(0, max(0, self._total_frames - 1))
        else:
            self._frame_slider.setRange(0, 0)

        self._frame_jump.blockSignals(True)
        if self._total_frames > 0:
            self._frame_jump.setRange(0, max(0, self._total_frames - 1))
            self._frame_jump.setValue(0)
        else:
            self._frame_jump.setRange(0, 0)
            self._frame_jump.setValue(0)
        self._frame_jump.blockSignals(False)

        self._suppress_seek = True
        self._frame_slider.setValue(0)
        self._suppress_seek = False

        self._update_frame_info(0)
        self._refresh_span_table()
        self._update_subtitle_display(0)

        self._player.setSource(QUrl.fromLocalFile(str(item.video_path.resolve())))
        self._player.setPlaybackRate(float(self._speed_combo.currentData()))
        self._player.setPosition(0)

    def _toggle_play(self) -> None:
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            self._play_button.setText("Play")
        else:
            self._player.play()
            self._play_button.setText("Pause")

    def _on_speed_changed(self) -> None:
        self._player.setPlaybackRate(float(self._speed_combo.currentData()))

    def _on_slider_pressed(self) -> None:
        self._slider_dragging = True

    def _on_slider_released(self) -> None:
        self._slider_dragging = False
        self._seek_to_frame(self._frame_slider.value())

    def _on_slider_moved(self, frame: int) -> None:
        self._update_frame_info(frame)
        self._update_subtitle_display(frame)
        self._seek_to_frame(frame)

    def _on_position_changed(self, position_ms: int) -> None:
        if self._slider_dragging:
            return
        self._update_position_ui(position_ms)

    def _update_position_ui(self, position_ms: int) -> int:
        frame = self._frame_from_position_ms(position_ms)
        if frame < 0:
            frame = 0
        if self._total_frames:
            frame = min(frame, self._total_frames - 1)
        self._suppress_seek = True
        self._frame_slider.setValue(frame)
        self._suppress_seek = False
        if not self._frame_jump.hasFocus():
            self._frame_jump.blockSignals(True)
            self._frame_jump.setValue(frame)
            self._frame_jump.blockSignals(False)
        self._update_frame_info(frame)
        self._update_subtitle_display(frame)
        return frame

    def _frame_from_position_ms(self, position_ms: int) -> int:
        if self._fps <= 0:
            return 0
        return int((position_ms * self._fps) / 1000.0 + 1e-6)

    def _position_ms_from_frame(self, frame: int) -> int:
        if self._fps <= 0:
            return 0
        return int(round((frame / self._fps) * 1000.0))

    def _seek_to_frame(self, frame: int) -> None:
        if self._suppress_seek or self._fps <= 0:
            return
        frame = max(0, frame)
        if self._total_frames:
            frame = min(frame, self._total_frames - 1)
        self._player.setPosition(self._position_ms_from_frame(frame))

    def _maybe_start_step(self) -> None:
        if self._step_in_progress or self._total_frames <= 0 or self._slider_dragging:
            return
        direction = 0
        if self._step_hold_right and not self._step_hold_left:
            direction = 1
        if self._step_hold_left and not self._step_hold_right:
            direction = -1
        if direction == 0:
            return

        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            self._play_button.setText("Play")

        current_frame = self._frame_slider.value()
        target_frame = current_frame + direction
        if target_frame < 0 or target_frame >= self._total_frames:
            return
        self._start_step(direction, target_frame)

    def _start_step(self, direction: int, target_frame: int) -> None:
        self._step_in_progress = True
        self._step_target_frame = int(target_frame)
        step_rate = 2.0
        if direction < 0:
            self._player.setPosition(self._position_ms_from_frame(int(target_frame)))
        self._player.setPlaybackRate(step_rate)
        self._player.play()
        self._step_poll_timer.start()

    def _on_step_tick(self) -> None:
        if not self._step_in_progress or self._step_target_frame is None:
            self._step_poll_timer.stop()
            return
        current_frame = self._update_position_ui(self._player.position())
        if current_frame < self._step_target_frame:
            return

        self._step_poll_timer.stop()
        self._player.pause()
        self._play_button.setText("Play")
        self._player.setPlaybackRate(float(self._speed_combo.currentData()))
        self._step_in_progress = False
        self._step_target_frame = None
        QTimer.singleShot(0, self._maybe_start_step)

    def _update_frame_info(self, frame: int) -> None:
        if self._total_frames:
            self._frame_info.setText(f"Frame: {frame} / {self._total_frames - 1} (total {self._total_frames})")
        else:
            self._frame_info.setText("Frame: - / -")

    def _jump_to_spinbox_frame(self) -> None:
        self._frame_jump.interpretText()
        self._jump_to_frame(self._frame_jump.value())

    def _jump_to_frame(self, frame: int) -> None:
        if self._total_frames <= 0:
            return
        frame = max(0, min(int(frame), self._total_frames - 1))
        self._frame_slider.setValue(frame)
        self._update_subtitle_display(frame)
        self._seek_to_frame(frame)

    def _step_speed(self, delta: int) -> None:
        index = self._speed_combo.currentIndex()
        index = max(0, min(index + int(delta), self._speed_combo.count() - 1))
        self._speed_combo.setCurrentIndex(index)

    def _set_tree_reviewed_state(self, dir_path: Path, reviewed: bool) -> None:
        indicator = self._review_indicator_by_dir.get(dir_path.resolve())
        if indicator is None:
            return
        indicator.setChecked(bool(reviewed))

    def _on_reviewed_changed(self, state: int) -> None:
        if self._current_item is None:
            return
        reviewed = Qt.CheckState(state) == Qt.CheckState.Checked
        if self._current_long_caption is None:
            try:
                self._current_long_caption = read_json(self._current_item.long_caption_path)
            except Exception as e:  # noqa: BLE001
                QMessageBox.critical(self, "Write failed", str(e))
                return
            spans = self._current_long_caption.get("spans")
            if isinstance(spans, list):
                self._current_spans = spans
            else:
                self._current_spans = []
                self._current_long_caption["spans"] = self._current_spans

        self._current_long_caption["reviewed"] = bool(reviewed)
        if not self._save_current_long_caption():
            return
        self._set_tree_reviewed_state(self._current_item.dir_path.resolve(), bool(reviewed))

    def _rebuild_span_index_lookup(self) -> None:
        index_map: dict[int, int] = {}
        for idx, span in enumerate(self._current_spans or []):
            try:
                start_val = int(span.get("start_frame", -1))
            except (TypeError, ValueError):
                continue
            if start_val >= 0:
                index_map[start_val] = idx
        self._span_index_by_start = index_map

    def _translation_file_for_item(self, item: DatasetItem) -> Path | None:
        root = self._config.translation_root
        if root is None:
            return None
        rel_path: Path
        try:
            rel_path = item.dir_path.relative_to(self._config.data_root)
        except ValueError:
            try:
                rel_path = item.dir_path.resolve().relative_to(self._config.data_root.resolve())
            except Exception:  # noqa: BLE001
                rel_path = Path(item.sport) / item.event
        return (root / rel_path / "translations.json").resolve()

    def _load_translations_for_item(self, item: DatasetItem) -> None:
        self._current_translations = {}
        self._current_translation_raw = None
        self._current_translation_path = None
        translation_file = self._translation_file_for_item(item)
        if translation_file is None or not translation_file.exists():
            return
        self._current_translation_path = translation_file
        try:
            raw = read_json(translation_file)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Translation load failed", str(e))
            self._current_translation_path = None
            return
        self._current_translation_raw = raw

        entries: list[Any]
        if isinstance(raw, dict):
            spans_value = raw.get("spans")
            translations_value = raw.get("translations")
            if isinstance(spans_value, list):
                entries = spans_value
            elif isinstance(translations_value, list):
                entries = translations_value
            else:
                entries = []
        elif isinstance(raw, list):
            entries = raw
        else:
            entries = []

        translations: dict[int, str] = {}
        for idx, entry in enumerate(entries):
            entry_index: int | None = None
            entry_text: str | None = None
            if isinstance(entry, dict):
                text_raw = entry.get("text") or entry.get("translation") or entry.get("caption_cn")
                if text_raw is not None:
                    entry_text = str(text_raw)
                index_raw = entry.get("index")
                if index_raw is None:
                    index_raw = entry.get("span_index")
                if index_raw is not None:
                    try:
                        entry_index = int(index_raw)
                    except (TypeError, ValueError):
                        entry_index = None
                if entry_index is None:
                    start_raw = entry.get("start_frame")
                    if start_raw is not None:
                        try:
                            start_val = int(start_raw)
                        except (TypeError, ValueError):
                            start_val = None
                        if start_val is not None:
                            entry_index = self._span_index_by_start.get(start_val)
            elif isinstance(entry, str):
                entry_text = entry
                entry_index = idx
            if entry_text is None:
                continue
            if entry_index is None:
                entry_index = idx
            translations[entry_index] = entry_text
        self._current_translations = translations

    def _refresh_span_table(self) -> None:
        spans = self._current_spans or []
        self._updating_span_table = True
        self._span_table.setRowCount(len(spans))
        for row, span in enumerate(spans):
            start_item = QTableWidgetItem(str(span.get("start_frame", "-")))
            start_item.setFlags(start_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            end_item = QTableWidgetItem(str(span.get("end_frame", "-")))
            end_item.setFlags(end_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            chunk_item = QTableWidgetItem(str(span.get("chunk_index", "-")))
            chunk_item.setFlags(chunk_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            caption_text = span.get("caption") or ""
            caption_item = QTableWidgetItem(caption_text)
            caption_item.setFlags(caption_item.flags() | Qt.ItemFlag.ItemIsEditable)

            self._span_table.setItem(row, 0, start_item)
            self._span_table.setItem(row, 1, end_item)
            self._span_table.setItem(row, 2, chunk_item)
            self._span_table.setItem(row, 3, caption_item)

        self._span_table.resizeRowsToContents()
        self._updating_span_table = False
        self._highlight_span_row(None)

    def _highlight_span_row(self, row: int | None) -> None:
        self._span_table.blockSignals(True)
        self._span_table.clearSelection()
        if row is not None and 0 <= row < self._span_table.rowCount():
            self._span_table.selectRow(row)
            anchor = self._span_table.item(row, 0)
            if anchor is not None:
                self._span_table.scrollToItem(
                    anchor,
                    QAbstractItemView.ScrollHint.PositionAtCenter,
                )
        self._span_table.blockSignals(False)

    def _update_subtitle_display(self, frame: int) -> None:
        spans = self._current_spans or []
        if not spans:
            self._subtitle_label.setText("No subtitle for current frame.")
            self._active_span_row = None
            self._highlight_span_row(None)
            self._subtitle_translation_label.setText("No translation for current frame.")
            return
        active_index = self._find_active_span_index(frame)
        if active_index is None:
            self._subtitle_label.setText("No subtitle for current frame.")
            self._active_span_row = None
            self._highlight_span_row(None)
            self._subtitle_translation_label.setText("No translation for current frame.")
            return

        caption_text = spans[active_index].get("caption") or "(empty subtitle)"
        self._subtitle_label.setText(caption_text)
        translation_text = self._current_translations.get(active_index)
        if translation_text:
            self._subtitle_translation_label.setText(translation_text)
        else:
            self._subtitle_translation_label.setText("No translation for this subtitle.")
        if self._active_span_row != active_index:
            self._active_span_row = active_index
            self._highlight_span_row(active_index)

    def _find_active_span_index(self, frame: int) -> int | None:
        for idx, span in enumerate(self._current_spans or []):
            try:
                start = int(span.get("start_frame", 0))
                end = int(span.get("end_frame", -1))
            except (TypeError, ValueError):
                continue
            if start <= frame <= end:
                return idx
        return None

    def _on_span_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_span_table or self._current_long_caption is None:
            return
        model_index = self._span_table.indexFromItem(item)
        if model_index.column() != 3:
            return
        row = model_index.row()
        spans = self._current_spans or []
        if row < 0 or row >= len(spans):
            return

        previous_caption = spans[row].get("caption", "")
        spans[row]["caption"] = item.text()
        if not self._save_current_long_caption():
            self._updating_span_table = True
            item.setText(previous_caption)
            self._updating_span_table = False
            return
        if self._active_span_row == row:
            self._subtitle_label.setText(item.text() or "(empty subtitle)")
        self._span_table.resizeRowToContents(row)

    def _save_current_long_caption(self) -> bool:
        if self._current_item is None or self._current_long_caption is None:
            return False
        try:
            write_json_atomic(self._current_item.long_caption_path, self._current_long_caption)
            return True
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Write failed", str(e))
            return False

    def _save_current_translations(self) -> bool:
        if self._current_translation_path is None:
            return True
        spans = self._current_spans or []
        entries: list[dict[str, Any]] = []
        for idx, span in enumerate(spans):
            start_val = span.get("start_frame", 0)
            end_val = span.get("end_frame", start_val)
            try:
                start_int = int(start_val)
            except (TypeError, ValueError):
                start_int = 0
            try:
                end_int = int(end_val)
            except (TypeError, ValueError):
                end_int = start_int
            entries.append(
                {
                    "index": idx,
                    "start_frame": start_int,
                    "end_frame": end_int,
                    "caption_en": span.get("caption") or "",
                    "caption_cn": self._current_translations.get(idx, ""),
                }
            )

        raw = self._current_translation_raw
        data_to_save: Any
        if isinstance(raw, dict):
            data_to_save = dict(raw)
            if isinstance(raw.get("spans"), list):
                data_to_save["spans"] = entries
            elif isinstance(raw.get("translations"), list):
                data_to_save["translations"] = entries
            else:
                data_to_save["spans"] = entries
        elif isinstance(raw, list):
            data_to_save = entries
        else:
            data_to_save = {"spans": entries}

        try:
            write_json_atomic(self._current_translation_path, data_to_save)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Translation write failed", str(e))
            return False
        self._current_translation_raw = data_to_save
        return True

    def _on_span_cell_double_clicked(self, row: int, column: int) -> None:
        if column == 3:
            return
        spans = self._current_spans or []
        if row < 0 or row >= len(spans):
            return
        try:
            start_frame = int(spans[row].get("start_frame"))
        except (TypeError, ValueError):
            return
        self._jump_to_frame(start_frame)

    def _merge_selected_spans(self) -> None:
        if not self._current_spans or self._current_long_caption is None:
            return
        selection = self._span_table.selectionModel()
        if selection is None:
            return
        selected_rows = sorted({index.row() for index in selection.selectedRows()})
        if len(selected_rows) < 2:
            return
        spans = self._current_spans
        if selected_rows[-1] >= len(spans):
            return
        expected_rows = list(range(selected_rows[0], selected_rows[0] + len(selected_rows)))
        if selected_rows != expected_rows:
            QMessageBox.warning(
                self,
                "Unable to merge",
                "Please select contiguous spans before merging.",
            )
            return

        target_row = selected_rows[0]
        selected_spans = [spans[idx] for idx in selected_rows]
        start_values: list[int] = []
        end_values: list[int] = []
        for span in selected_spans:
            try:
                start_values.append(int(span.get("start_frame", 0)))
            except (TypeError, ValueError):
                pass
            try:
                end_values.append(int(span.get("end_frame", 0)))
            except (TypeError, ValueError):
                pass
        if not start_values:
            start_values = [0]
        if not end_values:
            end_values = start_values

        merged_caption_parts = [str(span.get("caption") or "").strip() for span in selected_spans]
        merged_caption = "\n".join([part for part in merged_caption_parts if part])
        merged_translation_parts = [self._current_translations.get(idx, "").strip() for idx in selected_rows]
        merged_translation = "\n".join([part for part in merged_translation_parts if part])

        new_span = dict(selected_spans[0])
        new_span["start_frame"] = min(start_values)
        new_span["end_frame"] = max(end_values)
        new_span["caption"] = merged_caption or ""

        previous_spans = deepcopy(spans)
        previous_translations = dict(self._current_translations)

        rows_to_remove = set(selected_rows)
        new_spans: list[dict[str, Any]] = []
        new_translations: dict[int, str] = {}
        for idx, span in enumerate(spans):
            if idx == target_row:
                new_index = len(new_spans)
                new_spans.append(new_span)
                if merged_translation:
                    new_translations[new_index] = merged_translation
                continue
            if idx in rows_to_remove:
                continue
            new_index = len(new_spans)
            new_spans.append(span)
            existing_translation = self._current_translations.get(idx)
            if existing_translation:
                new_translations[new_index] = existing_translation

        self._current_spans = new_spans
        self._current_long_caption["spans"] = new_spans
        self._current_translations = new_translations
        if not self._save_current_long_caption():
            self._current_spans = previous_spans
            self._current_long_caption["spans"] = previous_spans
            self._current_translations = previous_translations
            self._refresh_span_table()
            self._update_subtitle_display(self._frame_slider.value())
            return
        if not self._save_current_translations():
            self._current_spans = previous_spans
            self._current_long_caption["spans"] = previous_spans
            self._current_translations = previous_translations
            self._save_current_long_caption()
            self._refresh_span_table()
            self._update_subtitle_display(self._frame_slider.value())
            return

        self._rebuild_span_index_lookup()
        self._refresh_span_table()
        self._highlight_span_row(target_row)
        self._span_table.selectRow(target_row)
        self._update_subtitle_display(self._frame_slider.value())

    def _open_current_json(self) -> None:
        if self._current_item is None:
            return
        try:
            open_path_in_editor(self._current_item.long_caption_path, self._config.external_editor)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Open failed", str(e))
