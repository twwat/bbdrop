"""
Gallery Properties Panel
The left column of the gallery Properties window's Overview tab, headed Details: the cover (the
whole image, in a box that follows its shape), a strip of thumbnails, and one fact per field.
Template, Image host and the Custom and Ext fields are edited in place; the empty Custom and Ext
fields fold under a Show Empty Fields button.

The panel does no network or database work on the GUI thread, and no
filesystem checks: it reads the queue item it is given and the file list (and
the folder's existence) the window passes in, and loads images on its own
thread pool.
"""

import os
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import QSize, Qt, QThreadPool, pyqtSignal
from PyQt6.QtWidgets import (
    QGridLayout, QLabel, QLineEdit, QMenu, QPushButton, QSizePolicy, QSpacerItem, QVBoxLayout, QWidget,
)

from src.core.host_registry import get_display_name
from src.gui.table_row_manager import format_timestamp_for_display, format_transfer_text
from src.gui.widgets.gallery_widgets import (
    FIT, ImageBox, PathText, ValueText, read_scaled_image, refresh_icons, repolish,
)
from src.gui.widgets.video_sheet_utils import resolve_sheet_path
from src.processing.tasks import BackgroundTask
from src.utils.format_utils import format_binary_size
from src.utils.logger import log

COVER_WIDTH = 270        # the column's width
COVER_MAX_HEIGHT = 360   # a portrait image at full height; a wider image makes a shorter box
STRIP_GAP_ABOVE = 5
TILE_HEIGHT = 36
TILE_GAP = 4
STRIP_SLOTS = 5
HEADING_GAP_ABOVE = 12
GRID_GAP_ABOVE = 6
LABEL_COLUMN = 88
ROW_GAP = 5
EMPTY_BUTTON_GAP = 8

DASH = "—"
DROP = " ▾"     # a value that opens a menu, and Show Empty Fields
UNFOLD = " ▴"   # Hide Empty Fields
SHOW_EMPTY_TEXT = "Show Empty Fields" + DROP
HIDE_EMPTY_TEXT = "Hide Empty Fields" + UNFOLD
# set_image_host_for_galleries skips galleries in these states
HOST_LOCKED_STATUSES = ("uploading", "completed")
HOST_LOCKED_TOOLTIP = "The image host can't be changed once a gallery has started uploading or has completed."

_CUSTOM_COLUMNS = ('CUSTOM1', 'CUSTOM2', 'CUSTOM3', 'CUSTOM4', 'EXT1', 'EXT2', 'EXT3', 'EXT4')
ONLINE_STATUS = 'online-status'  # the app's property for a status word in a QLabel (labels.qss)


def _field_label(name: str) -> str:
    """'CUSTOM3' -> 'Custom3', 'EXT1' -> 'Ext1': the table's column names."""
    return name.capitalize()


@dataclass(frozen=True)
class _SheetLookup:
    """A video's screenshot sheet, found on the pool thread: finding it checks files."""
    path: str
    in_memory: str


def _read_cover(source, side: int) -> tuple:
    """(the file read, its image) for a path or a _SheetLookup (runs on a pool thread)."""
    if isinstance(source, _SheetLookup):
        path = resolve_sheet_path(SimpleNamespace(path=source.path, screenshot_sheet_path=source.in_memory))
    else:
        path = source
    if not path:
        return '', None
    return path, read_scaled_image(path, side, FIT)


class _ThumbStrip(QWidget):
    """Five equal slots, 4 px apart, filled in order by the visible tiles."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(TILE_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.tiles: List[QWidget] = []

    def sizeHint(self) -> QSize:
        return QSize(COVER_WIDTH, TILE_HEIGHT)

    def relayout(self) -> None:
        shown = [t for t in self.tiles if not t.isHidden()][:STRIP_SLOTS]
        pitch = (self.width() + TILE_GAP) / STRIP_SLOTS
        for i, tile in enumerate(shown):
            x = round(i * pitch)
            tile.setGeometry(x, 0, round((i + 1) * pitch) - TILE_GAP - x, TILE_HEIGHT)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.relayout()


def _set_online_status(label: QLabel, status: Optional[str]) -> None:
    """The app's status colour for a status word (None: the label's normal colour)."""
    if label.property(ONLINE_STATUS) != status:
        label.setProperty(ONLINE_STATUS, status)
        repolish(label)


class GalleryPropertiesPanel(QWidget):
    """The cover, the thumbnail strip and the Details fields of one gallery."""

    # A thumbnail's filename, or '' for "+N": the window opens the Files tab on it
    show_files_requested = pyqtSignal(str)
    # The result of an edit made here, for the window's status line
    status_message = pyqtSignal(str)

    def __init__(self, main_window, gallery_path: str, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryPropertiesPanel")
        self._main_window = main_window
        self.gallery_path = gallery_path
        self._item = None
        self._renamed: Optional[bool] = None

        self._sources: List[str] = []
        self._folder_exists = True  # until a snapshot says otherwise
        self._shown_strip: Optional[tuple] = None
        self._cover_source = None  # a path, a _SheetLookup or None
        self._saved: Dict[str, str] = {}  # custom/ext field -> value last known to be stored
        self._unfolded = False

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        # A result is used only while its group's generation is current
        self._gens = {'cover': 0, 'thumbs': 0}
        self._live_signals: dict = {}  # (group, gen, key) -> task signals, kept until delivered
        self._targets: Dict[str, ImageBox] = {}

        self.value_widgets: Dict[str, QWidget] = {}
        self._rows: Dict[str, Tuple[QLabel, QWidget]] = {}  # key -> (label, value widget), in order

        self._build_ui()

    # ----------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        # No scroll area of its own: the window's body scrolls as one page
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # The cover: the whole image, in a box 270 wide whose height follows the image's shape.
        # No image, no box: it shows once an image has loaded.
        self.cover_box = ImageBox()
        self.cover_box.setFixedSize(COVER_WIDTH, COVER_MAX_HEIGHT)
        self.cover_box.set_clickable(False)
        self.cover_box.setVisible(False)
        self._targets['cover'] = self.cover_box
        layout.addWidget(self.cover_box)

        # The strip: four thumbnails and "+N", or up to five thumbnails
        self._strip_gap = QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        layout.addItem(self._strip_gap)
        self.thumb_strip = _ThumbStrip()
        self._tiles: List[ImageBox] = []
        for i in range(STRIP_SLOTS):
            tile = ImageBox(self.thumb_strip)
            tile.setObjectName(f"thumb{i}")
            tile.clicked.connect(lambda t=tile: self.show_files_requested.emit(t.file_name))
            tile.setVisible(False)
            self._tiles.append(tile)
            self._targets[tile.objectName()] = tile
        self.plus_tile = QPushButton(parent=self.thumb_strip)
        self.plus_tile.setToolTip("Show All Files")
        self.plus_tile.setCursor(Qt.CursorShape.PointingHandCursor)
        self.plus_tile.clicked.connect(lambda: self.show_files_requested.emit(''))
        self.plus_tile.setVisible(False)
        self.thumb_strip.tiles = self._tiles + [self.plus_tile]
        self.thumb_strip.setVisible(False)
        layout.addWidget(self.thumb_strip)

        self._heading_gap = QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        layout.addItem(self._heading_gap)  # 12 px while there is an image above
        self.heading = QLabel("Details")
        font = self.heading.font()
        font.setBold(True)
        self.heading.setFont(font)
        layout.addWidget(self.heading)
        layout.addSpacing(GRID_GAP_ABOVE)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(ROW_GAP)
        grid.setColumnMinimumWidth(0, LABEL_COLUMN)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self._grid = grid

        folder = PathText()
        folder.set_document_margin(0)
        self._add_row('FOLDER', "Folder:", folder)
        self._add_row('TAB', "Tab:", self._text_value())
        self._add_row('ADDED', "Added:", self._plain_value())
        self._add_row('FINISHED', "Finished:", self._plain_value())
        self._add_row('IMAGES', "Images:", self._plain_value())
        self._add_row('SIZE', "Size:", self._plain_value())
        self._add_row('TRANSFER', "Transfer:", self._plain_value())

        self._template_button = self._menu_button(self._open_template_menu)
        self._add_row('TEMPLATE', "Template:", self._template_button, centred=True)
        # Image host: a menu button, or a plain label once it can't change (both in one cell)
        self._host_button = self._menu_button(self._open_image_host_menu)
        self._host_label = self._plain_value()
        self._add_row('IMAGE_HOST', "Image host:", self._host_button, centred=True)
        self._grid.addWidget(self._host_label, self._grid.rowCount() - 1, 1)
        self._host_label.setVisible(False)

        self._add_row('GALLERY_ID', "Gallery ID:", self._plain_value())
        self._add_row('RENAMED', "Renamed:", self._plain_value())
        self._add_row('COVER', "Cover:", self._text_value())
        for name in _CUSTOM_COLUMNS:
            edit = QLineEdit()
            edit.editingFinished.connect(lambda f=name.lower(): self._commit_custom(f))
            self._add_row(name, _field_label(name) + ":", edit, centred=True)

        self.show_empty_button = QPushButton(SHOW_EMPTY_TEXT)
        self.show_empty_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_empty_button.clicked.connect(self._toggle_folded)
        layout.addSpacing(EMPTY_BUTTON_GAP)
        layout.addWidget(self.show_empty_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)

    @staticmethod
    def _plain_value() -> QLabel:
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    @staticmethod
    def _text_value() -> ValueText:
        """A value that may be long (a tab's name, a file's name): wraps anywhere, in full."""
        text = ValueText()
        text.set_document_margin(0)
        return text

    @staticmethod
    def _menu_button(on_click) -> QPushButton:
        button = QPushButton()
        button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(on_click)
        return button

    def _add_row(self, key: str, label_text: str, widget: QWidget, centred: bool = False) -> None:
        label = QLabel(label_text)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        row = self._grid.rowCount()
        vertical = Qt.AlignmentFlag.AlignVCenter if centred else Qt.AlignmentFlag.AlignTop
        self._grid.addWidget(label, row, 0, vertical)
        if isinstance(widget, QPushButton):
            self._grid.addWidget(widget, row, 1, Qt.AlignmentFlag.AlignLeft | vertical)
        else:
            self._grid.addWidget(widget, row, 1)
        self.value_widgets[key] = widget
        self._rows[key] = (label, widget)

    def _set_row_visible(self, key: str, visible: bool) -> None:
        for widget in self._rows[key]:
            widget.setVisible(visible)

    def row_labels(self) -> List[str]:
        """The labels of the rows showing, top to bottom."""
        return [label.text() for label, _widget in self._rows.values() if not label.isHidden()]

    def value_text(self, key: str) -> str:
        """The value a row shows."""
        widget = self.value_widgets[key]
        if isinstance(widget, ValueText):
            return widget.value()
        return widget.text()  # a label, a button or a line edit

    # --------------------------------------------------------------- values

    def refresh(self, item) -> None:
        """Show the item's current values. Safe to call on every change."""
        self._item = item
        if item is None:
            return

        is_archive = bool(getattr(item, 'is_from_archive', False))
        source = (getattr(item, 'source_archive_path', None) if is_archive else None) or item.path
        # Native separators (many galleries are stored as C:/...); normpath is string work only
        self.value_widgets['FOLDER'].set_value(os.path.normpath(source) if source else "")
        self.value_widgets['TAB'].set_value(getattr(item, 'tab_name', "") or DASH)
        self._show_time('ADDED', getattr(item, 'added_time', None))
        finished = self._finished(item)
        self._show_time('FINISHED', getattr(item, 'finished_time', None) if finished else None)

        is_video = (getattr(item, 'media_type', 'image') or 'image') == 'video'
        self._set_row_visible('IMAGES', not is_video)
        total = getattr(item, 'total_images', 0) or 0
        self.value_widgets['IMAGES'].setText(f"{getattr(item, 'uploaded_images', 0) or 0}/{total}" if total else DASH)
        size = getattr(item, 'total_size', 0) or 0
        self.value_widgets['SIZE'].setText(format_binary_size(size, precision=2) if size > 0 else DASH)
        self.value_widgets['TRANSFER'].setText(format_transfer_text(item) or DASH)

        self._template_button.setText((getattr(item, 'template_name', "") or DASH) + DROP)
        self._show_image_host(item)
        self.value_widgets['GALLERY_ID'].setText(getattr(item, 'gallery_id', "") or DASH)
        self._show_renamed()
        self.value_widgets['COVER'].set_value(self._cover_name(item) or DASH)

        for name in _CUSTOM_COLUMNS:
            field = name.lower()
            value = str(getattr(item, field, "") or "")
            self._saved[field] = value
            edit = self.value_widgets[name]
            if not self._being_edited(edit):  # what is being typed is left alone
                edit.setText(value)

        self._apply_folding()
        self._apply_sources()
        self._update_cover()
        refresh_icons(self)

    def set_renamed(self, renamed: Optional[bool]) -> None:
        """Whether the gallery has been renamed on its image host; None when not known."""
        self._renamed = renamed
        self._show_renamed()

    def _display_status(self, item) -> str:
        """The status the table shows (it waits for file hosts); the item's own status without a tracker."""
        tracker = getattr(self._main_window, 'progress_tracker', None)
        if tracker is not None:
            try:
                return tracker.display_status(item)
            except Exception as e:
                log(f"Could not get the display status: {e}", level="debug", category="ui")
        return getattr(item, 'status', "") or ""

    def _finished(self, item) -> bool:
        return bool(getattr(item, 'finished_time', None)) and self._display_status(item) != 'uploading'

    def _show_time(self, key: str, timestamp) -> None:
        text, tooltip = format_timestamp_for_display(timestamp)
        label = self.value_widgets[key]
        label.setText(text or DASH)
        label.setToolTip(tooltip)

    @staticmethod
    def _cover_name(item) -> str:
        """The cover's file name: the first of the item's cover paths."""
        parts = [p.strip() for p in (getattr(item, 'cover_source_path', None) or "").split(";")]
        cover = next((p for p in parts if p), "")
        return os.path.basename(cover.replace("\\", "/")) if cover else ""

    def _show_image_host(self, item) -> None:
        host_id = getattr(item, 'image_host_id', "") or ""
        name = get_display_name(host_id) if host_id else DASH
        locked = getattr(item, 'status', "") in HOST_LOCKED_STATUSES
        # Once it can't change, it doesn't look editable: a plain label, and the tooltip says why
        self._host_button.setText(name + DROP)
        self._host_label.setText(name)
        self._host_label.setToolTip(HOST_LOCKED_TOOLTIP if locked else "")
        self._host_button.setVisible(not locked)
        self._host_label.setVisible(locked)
        shown = self._host_label if locked else self._host_button
        self.value_widgets['IMAGE_HOST'] = shown
        self._rows['IMAGE_HOST'] = (self._rows['IMAGE_HOST'][0], shown)

    def _show_renamed(self) -> None:
        """Yes or No for an IMX gallery with a gallery ID; a dash otherwise (or while not known)."""
        item = self._item
        applicable = (item is not None and self._renamed is not None
                      and getattr(item, 'image_host_id', None) == 'imx' and bool(getattr(item, 'gallery_id', None)))
        value = self.value_widgets['RENAMED']
        if not applicable:
            value.setText(DASH)
            _set_online_status(value, None)
            return
        value.setText("Yes" if self._renamed else "No")
        _set_online_status(value, 'online' if self._renamed else 'partial')

    @staticmethod
    def _being_edited(edit: QLineEdit) -> bool:
        return edit.hasFocus() or edit.isModified()

    def _apply_folding(self) -> None:
        """Fold the Custom and Ext fields that are empty under Show Empty Fields."""
        empty = [name for name in _CUSTOM_COLUMNS
                 if not self._saved.get(name.lower()) and not self._being_edited(self.value_widgets[name])]
        if not empty:
            self._unfolded = False
        for name in _CUSTOM_COLUMNS:
            self._set_row_visible(name, self._unfolded or name not in empty)
        self.show_empty_button.setVisible(bool(empty))
        self.show_empty_button.setText(HIDE_EMPTY_TEXT if self._unfolded else SHOW_EMPTY_TEXT)

    def _toggle_folded(self) -> None:
        self._unfolded = not self._unfolded
        self._apply_folding()

    # -------------------------------------------------------------- editing

    def _commit_custom(self, field: str) -> None:
        edit = self.value_widgets[field.upper()]
        value = edit.text()
        saved = self._saved.get(field, "")
        edit.setModified(False)
        if value == saved:
            return
        name = _field_label(field.upper())
        controller = self._main_window.gallery_table_controller
        if controller.set_custom_field(self.gallery_path, field, value):
            self._saved[field] = value
            self.status_message.emit(f"{name} saved")
        else:
            edit.setText(saved)
            self.status_message.emit(f"Couldn't save {name}")
        self._apply_folding()

    def _popup(self, anchor: QWidget, choices: List[Tuple[str, str]], current: str) -> Optional[str]:
        """Show a drop-down of (data, text) choices under the button; the chosen data, or None."""
        menu = QMenu(self)
        for data, text in choices:
            action = menu.addAction(text)
            action.setData(data)
            action.setCheckable(True)
            action.setChecked(data == current)
        chosen = menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        menu.deleteLater()
        return chosen.data() if chosen is not None else None

    def _template_choices(self) -> List[Tuple[str, str]]:
        names: List[str] = []
        try:
            from src.utils.templates import load_templates
            names = list(load_templates().keys())
        except Exception as e:
            log(f"Could not load templates for the properties panel: {e}", level="error", category="ui")
        current = getattr(self._item, 'template_name', "") or ""
        if current and current not in names:
            names.append(current)
        return [(name, name) for name in names]

    def _image_host_choices(self) -> List[Tuple[str, str]]:
        """The enabled image hosts, and the gallery's own even when it is disabled."""
        host_ids: List[str] = []
        try:
            from src.core.image_host_config import get_image_host_config_manager
            host_ids = list(get_image_host_config_manager().get_enabled_hosts().keys())
        except Exception as e:
            log(f"Could not load image hosts for the properties panel: {e}", level="error", category="ui")
        current = getattr(self._item, 'image_host_id', "") or ""
        if current and current not in host_ids:
            host_ids.append(current)
        return [(host_id, get_display_name(host_id)) for host_id in host_ids]

    def _open_template_menu(self) -> None:
        if self._item is None:
            return
        current = getattr(self._item, 'template_name', "") or ""
        name = self._popup(self._template_button, self._template_choices(), current)
        if not name or name == current:
            return
        self._main_window.context_menu_helper.set_template_for_galleries([self.gallery_path], name)
        self._resync()
        if (getattr(self._item, 'template_name', "") or "") == name:
            self.status_message.emit(f"Template set to {name}")
        else:
            self.status_message.emit("Couldn't change the template")

    def _open_image_host_menu(self) -> None:
        item = self._item
        if item is None or getattr(item, 'status', "") in HOST_LOCKED_STATUSES:
            return
        current = getattr(item, 'image_host_id', "") or ""
        host_id = self._popup(self._host_button, self._image_host_choices(), current)
        if not host_id or host_id == current:
            return
        self._main_window.set_image_host_for_galleries([self.gallery_path], host_id)
        self._resync()
        if (getattr(self._item, 'image_host_id', "") or "") == host_id:
            self.status_message.emit(f"Image host set to {get_display_name(host_id)}")
        else:
            self.status_message.emit("Couldn't change the image host")

    def _resync(self) -> None:
        """Show what was really saved: a change can be refused, and then no gallery_changed follows."""
        try:
            current = self._main_window.queue_manager.get_item(self.gallery_path)
        except Exception as e:
            log(f"Could not re-read the gallery: {e}", level="debug", category="ui")
            return
        if current is not None:
            self.refresh(current)

    # ------------------------------------------------------- cover and strip

    def set_thumbnail_sources(self, paths: List[str], folder_exists: bool = True) -> None:
        """Full paths of the gallery's images, in Explorer order (GallerySnapshot.source.files),
        and whether its folder exists (GallerySnapshot.source.exists, read on a pool thread)."""
        self._sources = list(paths or [])
        self._folder_exists = bool(folder_exists)
        self._apply_sources()
        self._update_cover()

    def _is_image_folder(self) -> bool:
        item = self._item
        return (item is not None and not getattr(item, 'is_from_archive', False)
                and (getattr(item, 'media_type', 'image') or 'image') != 'video')

    def _folder_missing(self) -> bool:
        return self._is_image_folder() and not self._folder_exists

    def _cover_choice(self):
        """What the cover shows: an image path, a _SheetLookup, or None (no box)."""
        item = self._item
        if item is None or self._folder_missing():
            return None
        cover = next((p.strip() for p in (getattr(item, 'cover_source_path', None) or "").split(";") if p.strip()), "")
        if cover:
            return cover
        if getattr(item, 'is_from_archive', False):
            return None
        if (getattr(item, 'media_type', 'image') or 'image') == 'video':
            # Finding the sheet checks files: the load task does it on the pool thread
            return _SheetLookup(getattr(item, 'path', '') or '', getattr(item, 'screenshot_sheet_path', '') or '')
        return self._sources[0] if self._sources else None

    def _strip_files(self) -> List[str]:
        """The images after the one the cover shows."""
        if not self._is_image_folder() or self._folder_missing():
            return []
        cover = self._cover_choice()
        key = os.path.normcase(os.path.normpath(cover)) if isinstance(cover, str) else None
        return [p for p in self._sources if os.path.normcase(os.path.normpath(p)) != key]

    def _apply_sources(self) -> None:
        rest = self._strip_files()
        if len(rest) <= STRIP_SLOTS:
            shown, extra = rest, 0
        else:
            shown, extra = rest[:STRIP_SLOTS - 1], len(rest) - (STRIP_SLOTS - 1)
        key = (tuple(shown), extra)
        if key == self._shown_strip:
            return
        self._shown_strip = key
        self._gens['thumbs'] += 1
        for i, tile in enumerate(self._tiles):
            path = shown[i] if i < len(shown) else None
            tile.set_image(None)
            tile.file_name = os.path.basename(path) if path else ""
            tile.setToolTip(tile.file_name)
            tile.setVisible(path is not None)
            if path is not None:
                self._load('thumbs', tile.objectName(), path, TILE_HEIGHT * 2)
        self.plus_tile.setText(f"+{extra}" if extra else "")
        self.plus_tile.setVisible(extra > 0)
        self.thumb_strip.setVisible(bool(shown))
        self._update_gaps()
        self.thumb_strip.relayout()

    def _update_gaps(self) -> None:
        """The strip sits 5 px under the cover, and Details 12 px under whatever image is above it."""
        cover = not self.cover_box.isHidden()
        strip = not self.thumb_strip.isHidden()
        self._strip_gap.changeSize(0, STRIP_GAP_ABOVE if cover and strip else 0,
                                   QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self._heading_gap.changeSize(0, HEADING_GAP_ABOVE if cover or strip else 0,
                                     QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.layout().invalidate()

    def thumb_tiles(self) -> List[ImageBox]:
        """The thumbnail tiles showing, left to right (not "+N")."""
        return [t for t in self._tiles if not t.isHidden()]

    def _update_cover(self) -> None:
        source = self._cover_choice()
        if source == self._cover_source:
            return
        self._cover_source = source
        self._gens['cover'] += 1  # drops a load of the previous cover
        self.cover_box.set_image(None)
        self.cover_box.setVisible(False)  # the box waits for the image: its shape decides its height
        self._update_gaps()
        if source is not None:
            self._load('cover', 'cover', source, COVER_MAX_HEIGHT)

    def _show_cover(self, image) -> None:
        """Show the whole image: 270 wide, as tall as its shape needs, up to COVER_MAX_HEIGHT."""
        height = min(COVER_MAX_HEIGHT, round(COVER_WIDTH * image.height() / image.width()))
        self.cover_box.setFixedSize(COVER_WIDTH, max(1, height))
        self.cover_box.set_image(image)
        self.cover_box.setVisible(True)
        self._update_gaps()

    def _load(self, group: str, key: str, source, side: int) -> None:
        """Read an image, or find a video's sheet and read it, on the pool thread."""
        gen = self._gens[group]
        side = round(side * max(1.0, self.devicePixelRatioF()))
        task = BackgroundTask(lambda: ((group, gen), key) + _read_cover(source, side))
        task.signals.finished.connect(self._on_image_loaded)
        self._live_signals[(group, gen, key)] = task.signals
        self._pool.start(task)

    def _on_image_loaded(self, result) -> None:
        (group, gen), key, _path, image = result
        self._live_signals.pop((group, gen, key), None)
        if gen != self._gens[group]:
            return
        target = self._targets.get(key)
        if target is None:
            return
        ok = image is not None and not image.isNull()
        if key == 'cover':
            if ok:
                self._show_cover(image)
            else:
                self.cover_box.set_image(None)
                self.cover_box.setVisible(False)
                self._update_gaps()
            return
        target.set_image(image if ok else None)

    # ------------------------------------------------------------ lifecycle

    def shutdown(self) -> None:
        """Stop image loading. The window calls this whenever it closes."""
        for group in self._gens:
            self._gens[group] += 1
        self._pool.clear()
        self._pool.waitForDone(2000)
