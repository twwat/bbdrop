# GUI Dialog Tests

Tests for the dialogs in `src/gui/dialogs/`.

```bash
venv/Scripts/python.exe -m pytest -n 0 tests/unit/gui/dialogs -q
```

The Manage Files dialog became the gallery Files panel (`src/gui/widgets/gallery_files_panel.py`);
its tests moved with it to `tests/unit/gui/widgets/test_gallery_files_panel.py`.
