"""Context menu acts on explicit paths (used by the gallery window's menu button),
and 'Manage Files...' is now 'Properties...'."""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest
from PyQt6.QtCore import QMutex, QPoint

from src.gui.gallery_events import get_gallery_events
from src.gui.widgets.context_menu_helper import GalleryContextMenuHelper

P = "/path/to/gallery"


def _item(path=P, status="ready", tab_name="Main", media_type="image"):
    return SimpleNamespace(
        path=path, name="Gallery", status=status, tab_name=tab_name,
        media_type=media_type, cover_source_path=None, cover_result=None,
        total_images=3, uploaded_images=0, db_id=None, template_name="Default",
    )


@pytest.fixture
def mw():
    mw = MagicMock()
    mw.queue_manager.get_item.return_value = _item()
    mw.queue_manager.items = {P: _item()}
    mw.tab_manager.get_visible_tab_names.return_value = ["Main", "Archive", "All Tabs"]
    mw.gallery_table.current_tab = "Main"
    # The table has a different row selected; its menu methods are recorded here
    mw.gallery_table.table = Mock(spec=["start_selected_via_menu", "delete_selected_via_menu",
                                        "open_folders_via_menu"])
    return mw


@pytest.fixture
def helper(qtbot, mw):
    h = GalleryContextMenuHelper()
    h.set_main_window(mw)
    return h


def _texts(menu):
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def _trigger(menu, text):
    for a in menu.actions():
        if a.text() == text:
            a.trigger()
            return
    raise AssertionError(f"{text!r} not in {_texts(menu)}")


@pytest.mark.unit
class TestProperties:

    def test_properties_replaces_manage_files(self, helper):
        texts = _texts(helper.create_context_menu(QPoint(0, 0), [P]))
        assert "Properties..." in texts
        assert "Manage Files..." not in texts

    def test_properties_delegates_with_the_one_path(self, helper):
        with patch.object(helper, "_delegate_to_main_window") as d:
            _trigger(helper.create_context_menu(QPoint(0, 0), [P]), "Properties...")
        d.assert_called_once_with("open_gallery_properties", P)

    def test_properties_shown_for_video(self, helper, mw):
        mw.queue_manager.get_item.return_value = _item(media_type="video")
        texts = _texts(helper.create_context_menu(QPoint(0, 0), [P]))
        assert "Properties..." in texts

    def test_window_mode_omits_properties(self, helper):
        texts = _texts(helper.create_context_menu(QPoint(0, 0), [P], for_window=True))
        assert "Properties..." not in texts
        assert "Rename Gallery" in " ".join(texts)


@pytest.mark.unit
class TestWindowModeUsesGivenPath:

    def test_window_mode_start_uses_given_path(self, helper, mw):
        menu = helper.create_context_menu(QPoint(0, 0), [P], for_window=True)
        _trigger(menu, "Start Selected")
        mw.gallery_table.table.start_selected_via_menu.assert_called_once_with([P])

    @pytest.mark.parametrize("go_on", [False, True])
    def test_window_mode_start_asks_before_start(self, helper, mw, go_on):
        before_start = Mock(return_value=go_on)
        menu = helper.create_context_menu(QPoint(0, 0), [P], for_window=True, before_start=before_start)
        _trigger(menu, "Start Selected")
        before_start.assert_called_once_with()
        if go_on:
            mw.gallery_table.table.start_selected_via_menu.assert_called_once_with([P])
        else:
            mw.gallery_table.table.start_selected_via_menu.assert_not_called()

    def test_window_mode_delete_uses_given_path(self, helper, mw):
        # The real table widget method, with the table having another row selected
        from src.gui.widgets.gallery_table import GalleryTableWidget
        table = mw.gallery_table.table = Mock(spec=["delete_selected_via_menu", "parent"])
        table.delete_selected_via_menu.side_effect = (
            lambda paths=None: GalleryTableWidget.delete_selected_via_menu(table, paths))
        table.parent.return_value = mw
        mw.queue_manager.get_item.return_value = _item()
        menu = helper.create_context_menu(QPoint(0, 0), [P], for_window=True)
        _trigger(menu, "Delete Selected")
        mw.gallery_queue_controller.delete_items.assert_called_once_with([P], ["Gallery"])
        mw.delete_selected_items.assert_not_called()

    def test_normal_menu_still_calls_without_paths(self, helper, mw):
        _trigger(helper.create_context_menu(QPoint(0, 0), [P]), "Start Selected")
        mw.gallery_table.table.start_selected_via_menu.assert_called_once_with()

    def test_window_mode_move_excludes_items_own_tab(self, helper, mw):
        mw.queue_manager.get_item.return_value = _item(tab_name="Archive")
        mw.gallery_table.current_tab = "Main"
        menu = helper.create_context_menu(QPoint(0, 0), [P], for_window=True)
        move = next(a.menu() for a in menu.actions() if a.text() == "Move to tab...")
        assert _texts(move) == ["Main"]

    def test_normal_move_excludes_tables_current_tab(self, helper, mw):
        mw.queue_manager.get_item.return_value = _item(tab_name="Archive")
        menu = helper.create_context_menu(QPoint(0, 0), [P])
        move = next(a.menu() for a in menu.actions() if a.text() == "Move to tab...")
        assert _texts(move) == ["Archive"]


@pytest.mark.unit
class TestDeleteItems:

    def test_delete_items_skips_uploading(self):
        from src.gui.gallery_queue_controller import GalleryQueueController
        mw = Mock()
        mw.queue_manager.mutex = QMutex()
        mw.queue_manager.get_item.return_value = _item(status="uploading")
        mw.queue_manager.remove_items.return_value = []
        mw._confirm_removal.return_value = True
        controller = GalleryQueueController(mw)
        controller.delete_items([P], ["Gallery"])
        mw._remove_galleries_batch.assert_not_called()

    def test_delete_selected_items_calls_delete_items(self):
        from src.gui.gallery_queue_controller import COL_NAME, GalleryQueueController
        mw = Mock()
        table = mw.gallery_table.table
        cell = Mock()
        cell.row.return_value = 0
        table.selectedItems.return_value = [cell]
        name_item = Mock()
        name_item.data.return_value = P
        name_item.text.return_value = "g1"
        table.item.side_effect = lambda row, col: name_item if col == COL_NAME else None
        controller = GalleryQueueController(mw)
        with patch.object(controller, "delete_items") as di:
            controller.delete_selected_items()
        di.assert_called_once_with([P], ["g1"])


@pytest.mark.unit
class TestCoverEvents:

    def test_apply_cover_emits_gallery_changed(self, helper, mw, qtbot):
        item = mw.queue_manager.items[P]
        with qtbot.waitSignal(get_gallery_events().gallery_changed, timeout=1000) as sig:
            helper.apply_cover(P, "/path/to/gallery/cover.jpg")
        assert sig.args == [P]
        assert item.cover_source_path == "/path/to/gallery/cover.jpg"
        mw.queue_manager._schedule_debounced_save.assert_called_with([P])

    def test_apply_cover_none_clears_cover(self, helper, mw, qtbot):
        item = mw.queue_manager.items[P]
        item.cover_source_path = "/x.jpg"
        item.cover_result = {"a": 1}
        with qtbot.waitSignal(get_gallery_events().gallery_changed, timeout=1000):
            helper.apply_cover(P, None)
        assert item.cover_source_path is None and item.cover_result is None

    def test_set_template_emits_gallery_changed_for_each_path(self, helper, mw, qtbot):
        mw.queue_manager.mutex = QMutex()
        mw.queue_manager.items = {"/a": _item("/a"), "/b": _item("/b")}
        mw.queue_manager.store.update_item_template.return_value = True
        seen = []
        get_gallery_events().gallery_changed.connect(seen.append)
        helper.set_template_for_galleries(["/a", "/b"], "Other")
        assert seen == ["/a", "/b"]
