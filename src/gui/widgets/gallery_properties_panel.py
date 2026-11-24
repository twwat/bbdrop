"""
Gallery Properties Panel
The left column of the gallery Properties window's Overview tab: the gallery's
cover, a strip of thumbnails and every table column's value for the gallery.
Template, Image host and the Custom and Ext fields can be edited here.

The panel does no network or database work on the GUI thread. It reads the
queue item it is given and the file list the window passes in, and loads
images on its own thread pool.
"""

import os
from typing import Dict, List, Optional

from PyQt6.QtCore import Qt, QThreadPool, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QTextEdit, QToolButton, QVBoxLayout,
    QWidget,
)
from PyQt6.QtGui import QTextOption

from src.core.host_registry import get_display_name
from src.gui.table_row_manager import format_timestamp_for_display, format_transfer_text, status_label
from src.gui.widgets.gallery_files_panel import read_scaled_image
from src.gui.widgets.gallery_table import GalleryTableWidget
from src.gui.widgets.video_sheet_utils import resolve_sheet_path
from src.processing.tasks import BackgroundTask
from src.utils.format_utils import format_binary_size
from src.utils.logger import log

COVER_SIZE = 240
THUMB_SIZE = 56
THUMB_COUNT = 5
COVER_CAPTION = "Cover"
FIRST_IMAGE_CAPTION = "First image"
SHEET_CAPTION = "Screenshot sheet"
UNKNOWN = "—"
NO_PREVIEW = "No preview"
# set_image_host_for_galleries skips galleries in these states
HOST_LOCKED_STATUSES = ("uploading", "completed")
HOST_LOCKED_TOOLTIP = "The image host can't be changed once a gallery has started uploading or has completed."

# Column values shown as rows, in column order. Left out: the order number, the
# status icon (its text is the "status text" row), the progress bar, the cover
# and action columns, the file host columns and the forum post column.
_ROW_COLUMNS = (
    'NAME', 'UPLOADED', 'STATUS_TEXT', 'ADDED', 'FINISHED', 'SIZE', 'TRANSFER', 'RENAMED',
    'TEMPLATE', 'IMAGE_HOST', 'GALLERY_ID',
    'CUSTOM1', 'CUSTOM2', 'CUSTOM3', 'CUSTOM4',
    'EXT1', 'EXT2', 'EXT3', 'EXT4',
    'ONLINE_IMX', 'MEDIA_TYPE',
)
_CUSTOM_COLUMNS = ('CUSTOM1', 'CUSTOM2', 'CUSTOM3', 'CUSTOM4', 'EXT1', 'EXT2', 'EXT3', 'EXT4')
_COLUMN_LABELS = {name: label for _idx, name, label, *_rest in GalleryTableWidget.COLUMNS}


class _ValueText(QTextEdit):
    """A read-only value that wraps anywhere, can be selected and always shows in full."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setProperty('propertiesRole', 'value')
        self.document().setDocumentMargin(2)
        self._value = ""
        self._fit()

    def value(self) -> str:
        """The text as given (the document turns a non-breaking space into a plain one)."""
        return self._value

    def set_value(self, text: str) -> None:
        if self._value != text:
            self._value = text
            self.setPlainText(text)
        self._fit()

    def _fit(self) -> None:
        width = self.viewport().width()
        doc = self.document()
        doc.setTextWidth(width if width > 0 else 200)
        self.setFixedHeight(int(doc.size().height()) + 2 * self.frameWidth())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()


class GalleryPropertiesPanel(QWidget):
    """Cover, thumbnails and every column value of one gallery."""

    show_files_requested = pyqtSignal()

    def __init__(self, main_window, gallery_path: str, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryPropertiesPanel")
        self._main_window = main_window
        self.gallery_path = gallery_path
        self._item = None
        self._renamed: Optional[bool] = None

        self._sources: List[str] = []
        self._shown_sources: Optional[tuple] = None
        self._cover_source: Optional[str] = None
        self._saved: Dict[str, str] = {}  # custom/ext field -> value last known to be stored

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        # A result is used only while its group's generation is current
        self._gens = {'cover': 0, 'thumbs': 0}
        self._live_signals: dict = {}  # (group, gen, key) -> task signals, kept until delivered
        self._targets: Dict[str, QLabel] = {}

        self.value_widgets: Dict[str, QWidget] = {}
        self._row_widgets: Dict[str, tuple] = {}  # key -> (label, widget)
        self._thumb_labels: List[QLabel] = []
        self.plus_tile: Optional[QPushButton] = None

        self._build_ui()

    # ----------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setObjectName("propertiesScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        content = QWidget()
        content.setObjectName("propertiesContent")
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Cover
        self.cover_label = QLabel(NO_PREVIEW)
        self.cover_label.setProperty('propertiesRole', 'cover')
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setMinimumSize(COVER_SIZE, COVER_SIZE * 2 // 3)
        self.cover_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.cover_label)
        self._targets['cover'] = self.cover_label

        self.cover_caption = QLabel(FIRST_IMAGE_CAPTION)
        self.cover_caption.setProperty('propertiesRole', 'caption')
        self.cover_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.cover_caption)

        # Thumbnail strip
        self.thumb_strip = QWidget()
        self.thumb_layout = QHBoxLayout(self.thumb_strip)
        self.thumb_layout.setContentsMargins(0, 0, 0, 0)
        self.thumb_layout.setSpacing(4)
        self.thumb_layout.addStretch(1)
        layout.addWidget(self.thumb_strip)
        self.thumb_strip.setVisible(False)

        # Properties
        grid = QGridLayout()
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self._grid = grid

        self._add_row('path', "Folder or source", _ValueText())
        self._add_row('tab', "Tab", _ValueText())
        for name in _ROW_COLUMNS:
            self._add_row(name, _COLUMN_LABELS[name], self._make_value_widget(name))

        self.more_button = QToolButton()
        self.more_button.setObjectName("propertiesMoreFields")
        self.more_button.setText("More fields")
        self.more_button.setCheckable(True)
        self.more_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_button.setArrowType(Qt.ArrowType.RightArrow)
        self.more_button.toggled.connect(self._on_more_toggled)
        self.more_button.setVisible(False)
        layout.addWidget(self.more_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)

    def _make_value_widget(self, name: str) -> QWidget:
        if name == 'TEMPLATE':
            combo = QComboBox()
            combo.setProperty('propertiesRole', 'editor')
            self._fill_templates(combo)
            combo.activated.connect(self._on_template_activated)
            return combo
        if name == 'IMAGE_HOST':
            combo = QComboBox()
            combo.setProperty('propertiesRole', 'editor')
            self._fill_image_hosts(combo)
            combo.activated.connect(self._on_image_host_activated)
            return combo
        if name in _CUSTOM_COLUMNS:
            edit = QLineEdit()
            edit.setProperty('propertiesRole', 'editor')
            field = name.lower()
            edit.editingFinished.connect(lambda f=field: self._commit_custom(f))
            return edit
        return _ValueText()

    def _add_row(self, key: str, label_text: str, widget: QWidget) -> None:
        label = QLabel(label_text)
        label.setProperty('propertiesRole', 'label')
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        row = self._grid.rowCount()
        self._grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
        self._grid.addWidget(widget, row, 1)
        self.value_widgets[key] = widget
        self._row_widgets[key] = (label, widget)

    @staticmethod
    def _fill_templates(combo: QComboBox) -> None:
        try:
            from src.utils.templates import load_templates
            for name in load_templates().keys():
                combo.addItem(name, name)
        except Exception as e:
            log(f"Could not load templates for the properties panel: {e}", level="error", category="ui")

    @staticmethod
    def _fill_image_hosts(combo: QComboBox) -> None:
        try:
            from src.core.image_host_config import get_image_host_config_manager
            for host_id, config in get_image_host_config_manager().get_enabled_hosts().items():
                combo.addItem(config.name, host_id)
        except Exception as e:
            log(f"Could not load image hosts for the properties panel: {e}", level="error", category="ui")

    # --------------------------------------------------------------- values

    def refresh(self, item) -> None:
        """Show the item's current values. Safe to call on every change."""
        self._item = item
        if item is None:
            return

        is_archive = bool(getattr(item, 'is_from_archive', False))
        source = (getattr(item, 'source_archive_path', None) if is_archive else None) or item.path
        self.value_widgets['path'].set_value(source or "")
        self.value_widgets['tab'].set_value(getattr(item, 'tab_name', "") or "")

        for name in _ROW_COLUMNS:
            widget = self.value_widgets[name]
            if name == 'TEMPLATE':
                self._select_combo(widget, getattr(item, 'template_name', "") or "", str)
            elif name == 'IMAGE_HOST':
                host_id = getattr(item, 'image_host_id', "") or ""
                self._select_combo(widget, host_id, get_display_name)
            elif name in _CUSTOM_COLUMNS:
                self._show_custom(name.lower(), widget, str(getattr(item, name.lower(), "") or ""))
            else:
                widget.set_value(self._format_value(name, item))

        host_combo = self.value_widgets['IMAGE_HOST']
        host_locked = getattr(item, 'status', "") in HOST_LOCKED_STATUSES
        host_combo.setEnabled(not host_locked)
        host_combo.setToolTip(HOST_LOCKED_TOOLTIP if host_locked else "")

        self._apply_more_fields()
        self._apply_sources()
        self._update_cover()

    def set_renamed(self, renamed: Optional[bool]) -> None:
        """Whether the gallery has been renamed on its image host; None when not known or not applicable."""
        self._renamed = renamed
        self.value_widgets['RENAMED'].set_value(self._format_value('RENAMED', self._item))

    @staticmethod
    def _select_combo(combo: QComboBox, data: str, display) -> None:
        """Select the entry with this data, adding it when the list lacks it (for example a disabled host)."""
        index = combo.findData(data)
        if index < 0 and data:
            combo.addItem(display(data), data)
            index = combo.count() - 1
        combo.setCurrentIndex(index)

    def _show_custom(self, field: str, edit: QLineEdit, value: str) -> None:
        self._saved[field] = value
        if not edit.hasFocus() and edit.text() != value:
            edit.setText(value)

    def _display_status(self, item) -> str:
        """The status the table shows (it waits for file hosts); the item's own status without a tracker."""
        tracker = getattr(self._main_window, 'progress_tracker', None)
        if tracker is not None:
            try:
                return tracker.display_status(item)
            except Exception as e:
                log(f"Could not get the display status: {e}", level="debug", category="ui")
        return getattr(item, 'status', "") or ""

    def _format_value(self, name: str, item) -> str:
        """Format a column value the way the gallery table shows it."""
        if name == 'NAME':
            return item.name or os.path.basename(item.path) or "Unknown"
        if name == 'UPLOADED':
            total = getattr(item, 'total_images', 0) or 0
            return f"{getattr(item, 'uploaded_images', 0) or 0}/{total}" if total > 0 else ""
        if name == 'STATUS_TEXT':
            status = self._display_status(item)
            return status_label(status)
        if name == 'ADDED':
            return format_timestamp_for_display(getattr(item, 'added_time', None))[0]
        if name == 'FINISHED':
            if self._display_status(item) == 'uploading':
                return ""
            return format_timestamp_for_display(getattr(item, 'finished_time', None))[0]
        if name == 'SIZE':
            size = getattr(item, 'total_size', 0) or 0
            return format_binary_size(size, precision=2) if size > 0 else ""
        if name == 'TRANSFER':
            return format_transfer_text(item, precision=2)
        if name == 'RENAMED':
            return UNKNOWN if self._renamed is None else ("Yes" if self._renamed else "No")
        if name == 'GALLERY_ID':
            return getattr(item, 'gallery_id', "") or ""
        if name == 'ONLINE_IMX':
            status = getattr(item, 'imx_status', "") or ""
            checked, _tooltip = format_timestamp_for_display(getattr(item, 'imx_status_checked', None))
            return f"{status}, checked {checked}" if status and checked else status
        if name == 'MEDIA_TYPE':
            return (getattr(item, 'media_type', "") or "image").capitalize()
        return ""

    def _column_hidden(self, name: str) -> bool:
        """True when the table's header hides this column right now."""
        try:
            gallery_table = self._main_window.gallery_table
            table = getattr(gallery_table, 'table', gallery_table)
            return bool(table.isColumnHidden(getattr(GalleryTableWidget, f'COL_{name}')))
        except Exception as e:
            log(f"Could not read the table's column state: {e}", level="debug", category="ui")
            return False

    def _apply_more_fields(self) -> None:
        """Collapse Custom and Ext fields that are empty and whose table column is hidden."""
        expanded = self.more_button.isChecked()
        collapsed = 0
        for name in _CUSTOM_COLUMNS:
            label, edit = self._row_widgets[name]
            empty = not edit.text() and not self._saved.get(name.lower())
            hide = empty and self._column_hidden(name)
            if hide:
                collapsed += 1
            label.setVisible(expanded or not hide)
            edit.setVisible(expanded or not hide)
        self.more_button.setVisible(collapsed > 0 or expanded)

    def _on_more_toggled(self, checked: bool) -> None:
        self.more_button.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
        self._apply_more_fields()

    # -------------------------------------------------------------- editing

    def _commit_custom(self, field: str) -> None:
        edit = self.value_widgets[field.upper()]
        value = edit.text()
        if value == self._saved.get(field, ""):
            return
        controller = self._main_window.gallery_table_controller
        if controller.set_custom_field(self.gallery_path, field, value):
            self._saved[field] = value
        else:
            edit.setText(self._saved.get(field, ""))

    def _on_template_activated(self, index: int) -> None:
        combo = self.value_widgets['TEMPLATE']
        name = combo.itemData(index)
        if not name or name == getattr(self._item, 'template_name', None):
            return
        self._main_window.context_menu_helper.set_template_for_galleries([self.gallery_path], name)
        self._resync()

    def _on_image_host_activated(self, index: int) -> None:
        combo = self.value_widgets['IMAGE_HOST']
        host_id = combo.itemData(index)
        if not host_id or host_id == getattr(self._item, 'image_host_id', None):
            return
        self._main_window.set_image_host_for_galleries([self.gallery_path], host_id)
        self._resync()

    def _resync(self) -> None:
        """Show what was really saved: a change can be refused, and then no gallery_changed follows."""
        try:
            current = self._main_window.queue_manager.get_item(self.gallery_path)
        except Exception as e:
            log(f"Could not re-read the gallery: {e}", level="debug", category="ui")
            return
        if current is not None:
            self.refresh(current)

    # ------------------------------------------------------- cover and thumbs

    def set_thumbnail_sources(self, paths: List[str]) -> None:
        """Full paths of the gallery's images, in Explorer order (GallerySnapshot.local_files)."""
        self._sources = list(paths or [])
        self._apply_sources()
        self._update_cover()

    def _effective_sources(self) -> List[str]:
        item = self._item
        if item is not None and (getattr(item, 'is_from_archive', False)
                                 or getattr(item, 'media_type', 'image') == 'video'):
            return []
        return self._sources

    def _apply_sources(self) -> None:
        sources = self._effective_sources()
        key = tuple(sources)
        if key == self._shown_sources:
            return
        self._shown_sources = key
        self._rebuild_thumbs(sources)

    def _rebuild_thumbs(self, sources: List[str]) -> None:
        self._gens['thumbs'] += 1
        for label in self._thumb_labels:
            self._targets.pop(self._thumb_key(label), None)
            self.thumb_layout.removeWidget(label)
            label.deleteLater()
        self._thumb_labels = []
        if self.plus_tile is not None:
            self.thumb_layout.removeWidget(self.plus_tile)
            self.plus_tile.deleteLater()
            self.plus_tile = None

        shown = sources[:THUMB_COUNT]
        for i, path in enumerate(shown):
            label = QLabel()
            label.setProperty('propertiesRole', 'thumb')
            label.setFixedSize(THUMB_SIZE, THUMB_SIZE)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setToolTip(path)
            label.setObjectName(f"thumb{i}")
            self._thumb_labels.append(label)
            self.thumb_layout.insertWidget(self.thumb_layout.count() - 1, label)
            self._targets[self._thumb_key(label)] = label
            self._load('thumbs', self._thumb_key(label), path, THUMB_SIZE)

        extra = len(sources) - len(shown)
        if extra > 0:
            tile = QPushButton(f"+{extra}")
            tile.setProperty('propertiesRole', 'plusTile')
            tile.setFixedSize(THUMB_SIZE, THUMB_SIZE)
            tile.setToolTip("Show all files")
            tile.clicked.connect(self.show_files_requested)
            self.plus_tile = tile
            self.thumb_layout.insertWidget(self.thumb_layout.count() - 1, tile)

        self.thumb_strip.setVisible(bool(shown))

    @staticmethod
    def _thumb_key(label: QLabel) -> str:
        return label.objectName()

    def _cover_choice(self) -> tuple:
        """(caption, path or None) for the big preview."""
        item = self._item
        cover = ""
        if item is not None:
            parts = [p.strip() for p in (getattr(item, 'cover_source_path', None) or "").split(";")]
            cover = next((p for p in parts if p), "")
        if cover:
            return COVER_CAPTION, cover
        if item is None or getattr(item, 'is_from_archive', False):
            return FIRST_IMAGE_CAPTION, None
        if getattr(item, 'media_type', 'image') == 'video':
            sheet = resolve_sheet_path(item) or None
            return (SHEET_CAPTION if sheet else FIRST_IMAGE_CAPTION), sheet
        return FIRST_IMAGE_CAPTION, (self._sources[0] if self._sources else None)

    def _update_cover(self) -> None:
        caption, source = self._cover_choice()
        self.cover_caption.setText(caption)
        if source == self._cover_source:
            return
        self._cover_source = source
        self._gens['cover'] += 1  # drops a load of the previous cover
        self.cover_label.clear()
        if source is None:
            self.cover_label.setText(NO_PREVIEW)
            return
        self.cover_label.setText("")
        self._load('cover', 'cover', source, COVER_SIZE)

    def _load(self, group: str, key: str, path: str, max_side: int) -> None:
        gen = self._gens[group]
        task = BackgroundTask(lambda: ((group, gen), key, read_scaled_image(path, max_side)))
        task.signals.finished.connect(self._on_image_loaded)
        self._live_signals[(group, gen, key)] = task.signals
        self._pool.start(task)

    def _on_image_loaded(self, result) -> None:
        (group, gen), key, image = result
        self._live_signals.pop((group, gen, key), None)
        if gen != self._gens[group]:
            return
        label = self._targets.get(key)
        if label is None:
            return
        if image is None or image.isNull():
            label.setText(NO_PREVIEW if key == 'cover' else "")
            return
        label.setText("")
        label.setPixmap(QPixmap.fromImage(image))

    # ------------------------------------------------------------ lifecycle

    def shutdown(self) -> None:
        """Stop image loading. The window calls this whenever it closes."""
        for group in self._gens:
            self._gens[group] += 1
        self._pool.clear()
        self._pool.waitForDone(2000)
