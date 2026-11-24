"""
Gallery Attention Bar
The bar above the Properties window's tabs. It lists what needs action for one
gallery and offers the fix: one button labelled with the fix when there is
exactly one, "Fix N" when there are several. Offline images are listed but have
no fix (nothing reuploads missing images), so they are not counted in "Fix N";
a link beside the sentence leads to them in the Files tab.

The bar only reports what was asked for: the window decides what running a fix
means (see ``run_fix`` in gallery_journey.py).
"""

from typing import List

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from src.gui.gallery_details.snapshot import AttentionItem

OFFLINE_IMAGES_LINK = "Show offline images"


class GalleryAttentionBar(QWidget):
    """Lists the problems with a gallery and offers the fix."""

    fix_requested = pyqtSignal(list)  # the fixable AttentionItems
    show_offline_images_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryAttentionBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._fixable: List[AttentionItem] = []

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(8)

        self.text_label = QLabel()
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.text_label, 1)

        self.offline_images_button = QPushButton(OFFLINE_IMAGES_LINK)
        self.offline_images_button.setFlat(True)
        self.offline_images_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.offline_images_button.clicked.connect(self.show_offline_images_requested)
        layout.addWidget(self.offline_images_button)

        self.fix_button = QPushButton()
        self.fix_button.clicked.connect(self._on_fix_clicked)
        layout.addWidget(self.fix_button)

        self.setVisible(False)

    def set_items(self, items: List[AttentionItem]) -> None:
        """Show these problems; hide the bar when there are none."""
        self._fixable = [i for i in items if i.fix_label]
        if not items:
            self.text_label.setText("")
            self.setVisible(False)
            return

        count = len(items)
        lead = "1 thing needs attention" if count == 1 else f"{count} things need attention"
        self.text_label.setText(f"{lead}: " + " · ".join(i.text for i in items))

        self.offline_images_button.setVisible(any(i.kind == 'images_offline' for i in items))
        if self._fixable:
            self.fix_button.setText(
                self._fixable[0].fix_label if len(self._fixable) == 1 else f"Fix {len(self._fixable)}")
            self.fix_button.setVisible(True)
        else:
            self.fix_button.setVisible(False)
        self.setVisible(True)

    def _on_fix_clicked(self) -> None:
        self.fix_requested.emit(list(self._fixable))
