"""
Gallery Attention Bar
The bar under the Properties window's tab row. A dot, the lead "N things need attention:", and
one link per problem, one to a line. A link goes to what it names: a host's row, the step, the
Files tab; the row's own button does the fix, so there is one control for each action. With two
or more fixes the bar also holds one ``Fix All (N)`` button.

The bar is red (its dot and its bottom border) when any problem is a failure, amber otherwise.
Offline images are listed but have no fix (nothing reuploads missing images); their link opens
the Files tab on them.

The bar only reports what was asked for: the window decides what each link and Fix All mean
(see ``run_fix`` in gallery_journey.py).
"""

import html
from typing import List

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from src.gui.gallery_details.snapshot import AttentionItem
from src.gui.theme_manager import get_online_status_colors
from src.gui.widgets.gallery_widgets import StatusDot, _path_wrap_text, repolish

FAILURE_KINDS = ('host_failed', 'gallery_failed')
ITEM_HREF = "item:"
DOT_TOP = 5  # half the lead line's height, less the dot's radius
PATH_LINE = 400  # a path segment up to this wide keeps its spaces; a wider one may break there too


class GalleryAttentionBar(QWidget):
    """Lists the problems with a gallery, each as a link, and offers Fix All."""

    fix_all_requested = pyqtSignal(list)  # the fixable AttentionItems
    item_activated = pyqtSignal(object)  # the AttentionItem whose link was clicked
    show_offline_images_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryAttentionBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._items: List[AttentionItem] = []
        self._fixable: List[AttentionItem] = []
        self.severity = 'warning'
        self.setProperty('severity', self.severity)
        self.item_labels: List[QLabel] = []

        # Padding 6 x 14, 10 apart. The QSS bottom border is drawn inside the widget, so the
        # bottom margin counts it too.
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 6, 14, 6 + 1)
        layout.setSpacing(10)

        # The dot sits level with the lead line, the first of the stack
        self.dot = StatusDot(8)
        dot_column = QVBoxLayout()
        dot_column.setContentsMargins(0, DOT_TOP, 0, 0)
        dot_column.addWidget(self.dot)
        dot_column.addStretch(1)
        layout.addLayout(dot_column)
        layout.addSpacing(5)

        self._lines = QVBoxLayout()
        self._lines.setContentsMargins(0, 0, 0, 0)
        self._lines.setSpacing(2)
        self.lead_label = QLabel()
        self.lead_label.setObjectName("attentionLead")
        font = self.lead_label.font()
        font.setBold(True)
        self.lead_label.setFont(font)
        self._lines.addWidget(self.lead_label)
        layout.addLayout(self._lines, 1)

        self.fix_button = QPushButton()
        self.fix_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fix_button.clicked.connect(self._on_fix_clicked)
        layout.addWidget(self.fix_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.setVisible(False)

    def set_items(self, items: List[AttentionItem]) -> None:
        """Show these problems; hide the bar when there are none."""
        self._items = list(items)
        self._fixable = [i for i in items if i.fix_label]
        for label in self.item_labels:
            self._lines.removeWidget(label)
            label.deleteLater()
        self.item_labels = []
        if not items:
            self.lead_label.setText("")
            self.setVisible(False)
            return

        self.severity = 'failure' if any(i.kind in FAILURE_KINDS for i in items) else 'warning'
        if self.property('severity') != self.severity:
            self.setProperty('severity', self.severity)
            repolish(self)
        # Every refresh: the status colours follow the theme
        colours = get_online_status_colors()
        self.dot.set_color(colours['offline'] if self.severity == 'failure' else colours['partial'])

        count = len(items)
        self.lead_label.setText("1 thing needs attention:" if count == 1 else f"{count} things need attention:")
        for index, item in enumerate(items):
            label = QLabel()
            text = item.text
            if item.kind == 'folder_missing':
                # A QLabel breaks at spaces only: give a path its break points, as PathText does
                metrics = label.fontMetrics()
                head, colon, path = text.partition(": ")  # "Folder missing: <path>": only the path is glued
                text = head + colon + _path_wrap_text(
                    path, lambda segment: metrics.horizontalAdvance(segment) <= PATH_LINE)
            label.setText(f'<a href="{ITEM_HREF}{index}">{html.escape(text, quote=False)}</a>')
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                          | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
            label.linkActivated.connect(self._on_link)
            self._lines.addWidget(label)
            self.item_labels.append(label)

        if len(self._fixable) >= 2:
            self.fix_button.setText(f"Fix All ({len(self._fixable)})")
            self.fix_button.setVisible(True)
        else:
            self.fix_button.setVisible(False)
        self.setVisible(True)

    def _on_link(self, href: str) -> None:
        if not href.startswith(ITEM_HREF):
            return
        try:
            item = self._items[int(href[len(ITEM_HREF):])]
        except (ValueError, IndexError):
            return
        if item.kind == 'images_offline':
            self.show_offline_images_requested.emit()
        else:
            self.item_activated.emit(item)

    def _on_fix_clicked(self) -> None:
        self.fix_all_requested.emit(list(self._fixable))
