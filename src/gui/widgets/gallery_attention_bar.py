"""
Gallery Attention Bar
The bar under the Properties window's tab row, as in the approved mockup: a
partial-coloured dot, "<b>N things need attention:</b>" and the problems
separated by " · ", then one normal button for the fix. The button carries the
fix's own label when there is one fix, "Fix both" for two and "Fix all N" for
more. Offline images are listed but have no fix (nothing reuploads missing
images), so they are not counted; their part of the sentence is a link to them
in the Files tab.

The bar only reports what was asked for: the window decides what running a fix
means (see ``run_fix`` in gallery_journey.py).
"""

import html
from typing import List

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget

from src.gui.gallery_details.snapshot import AttentionItem
from src.gui.theme_manager import get_online_status_colors
from src.gui.widgets.gallery_style import accent_color, styled_button
from src.gui.widgets.gallery_widgets import StatusDot

OFFLINE_IMAGES_HREF = "offline"


def fix_button_text(fixable: List[AttentionItem]) -> str:
    if len(fixable) == 1:
        return fixable[0].fix_label
    if len(fixable) == 2:
        return "Fix both"
    return f"Fix all {len(fixable)}"


class GalleryAttentionBar(QWidget):
    """Lists the problems with a gallery and offers the fix."""

    fix_requested = pyqtSignal(list)  # the fixable AttentionItems
    show_offline_images_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryAttentionBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._fixable: List[AttentionItem] = []

        # The mockup's .attn: padding 6 x 14, 10 apart; the dot keeps 5 more after it. The
        # QSS bottom border is drawn inside the widget, so the bottom margin counts it too.
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 6, 14, 6 + 1)
        layout.setSpacing(10)

        self.dot = StatusDot(8)
        layout.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addSpacing(5)

        self.text_label = QLabel()
        self.text_label.setObjectName("attentionText")
        self.text_label.setTextFormat(Qt.TextFormat.RichText)
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.text_label.linkActivated.connect(self._on_link)
        layout.addWidget(self.text_label, 1)

        self.fix_button = styled_button("")
        self.fix_button.clicked.connect(self._on_fix_clicked)
        layout.addWidget(self.fix_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.setVisible(False)

    def set_items(self, items: List[AttentionItem]) -> None:
        """Show these problems; hide the bar when there are none."""
        self._fixable = [i for i in items if i.fix_label]
        if not items:
            self.text_label.setText("")
            self.setVisible(False)
            return

        # Every refresh: the status colours follow the theme
        self.dot.set_color(get_online_status_colors()['partial'])
        count = len(items)
        lead = "1 thing needs attention:" if count == 1 else f"{count} things need attention:"
        parts = [self._part(i) for i in items]
        self.text_label.setText(f"<b>{lead}</b> " + " · ".join(parts))

        if self._fixable:
            self.fix_button.setText(fix_button_text(self._fixable))
            self.fix_button.setVisible(True)
        else:
            self.fix_button.setVisible(False)
        self.setVisible(True)

    @staticmethod
    def _part(item: AttentionItem) -> str:
        text = html.escape(item.text, quote=False)
        if item.kind != 'images_offline':
            return text
        return (f'<a href="{OFFLINE_IMAGES_HREF}" style="color: {accent_color().name()}; '
                f'text-decoration: none;">{text}</a>')

    def _on_link(self, href: str) -> None:
        if href == OFFLINE_IMAGES_HREF:
            self.show_offline_images_requested.emit()

    def _on_fix_clicked(self) -> None:
        self.fix_requested.emit(list(self._fixable))
