"""Fixtures for the gallery Properties window data-layer tests."""

import os
import time
from types import SimpleNamespace

import pytest

from src.storage.database import QueueStore, _connect
from src.storage import forum_posting as fp


@pytest.fixture
def store_with_gallery(tmp_path):
    """A real QueueStore on a tmp DB with one completed gallery whose folder
    does not exist on disk. Returns (store, path, fk)."""
    store = QueueStore(db_path=str(tmp_path / 'test.db'))
    path = os.path.normpath(str(tmp_path / 'gal'))
    conn = _connect(store.db_path)
    conn.execute(
        "INSERT INTO galleries (path, name, status, added_ts) VALUES (?, ?, ?, ?)",
        (path, 'gal', 'completed', int(time.time())),
    )
    fk = conn.execute("SELECT id FROM galleries WHERE path = ?", (path,)).fetchone()[0]
    conn.close()
    return store, path, fk


@pytest.fixture
def tmp_db_with_gallery_post_and_tab_destination(tmp_path):
    """Real tmp DB: one gallery on a tab, one forum post for it, one tab
    destination. Returns (store, fk, db_path)."""
    db_path = str(tmp_path / 'forum.db')
    store = QueueStore(db_path=db_path)
    conn = _connect(db_path)
    try:
        conn.execute("INSERT INTO tabs (name, tab_type, display_order) VALUES ('T', 'user', 1)")
        tab_id = conn.execute("SELECT id FROM tabs WHERE name = 'T'").fetchone()[0]
        conn.execute(
            "INSERT INTO galleries (path, name, status, added_ts, tab_id) VALUES (?, ?, ?, ?, ?)",
            (os.path.normpath(str(tmp_path / 'gal')), 'gal', 'completed', int(time.time()), tab_id),
        )
        fk = conn.execute("SELECT id FROM galleries WHERE name = 'gal'").fetchone()[0]
        conn.commit()
        forum_fk = fp.insert_forum(conn, name='Forum', software_id='vbulletin_4_2_0',
                                   base_url='http://f.example')
        fp.add_tab_destination(conn, tab_id=tab_id, forum_fk=forum_fk, target_id='7', kind='subforum')
        fp.insert_forum_post(conn, gallery_fk=fk, forum_fk=forum_fk, kind='subforum',
                             target_id='7', body_hash='h', link_map={})
    finally:
        conn.close()
    return store, fk, db_path


@pytest.fixture
def make_item():
    """Factory for queue-item stand-ins: make_item(status='scan_failed', finished_time=None)."""
    def _make(**overrides):
        fields = {'status': 'completed', 'finished_time': 100, 'path': 'p', 'db_id': 1}
        fields.update(overrides)
        return SimpleNamespace(**fields)
    return _make
