#!/usr/bin/env python3
"""Unit tests for CompletionWorker threading safety.

The worker only tracks unnamed galleries. It never reads Qt widgets or
queue_manager state, and never writes the gallery's record (the upload
worker's save does that, once).
"""

import unittest
from unittest.mock import patch

from src.processing.artifact_handler import CompletionWorker


class TestCompletionWorkerThreading(unittest.TestCase):
    """Test thread safety of CompletionWorker."""

    def setUp(self):
        """Set up test fixtures."""
        self.worker = CompletionWorker()

    def tearDown(self):
        """Clean up after tests."""
        self.worker.stop()
        self.worker.wait(2000)

    def test_process_completion_queues_path_and_results(self):
        """process_completion (GUI thread) only queues; it reads no widgets."""
        path = "/test/gallery"
        results = {'gallery_id': 'test_id', 'gallery_name': 'test'}

        self.worker.process_completion(path, results)

        self.assertEqual(self.worker.completion_queue.get(timeout=1.0), (path, results))

    def test_background_tracks_unnamed_gallery_without_saving(self):
        """The background step tracks the unnamed gallery and writes no record."""
        results = {'gallery_id': 'test_id', 'gallery_name': 'TestGallery'}

        with patch('src.storage.gallery_management.save_unnamed_gallery') as track, \
                patch('src.storage.gallery_management.get_unnamed_galleries', return_value={}), \
                patch('src.storage.gallery_management.check_gallery_renamed', return_value=False), \
                patch('src.utils.templates.save_gallery_artifacts') as save:
            self.worker._process_completion_background("/test/gallery", results)

        track.assert_called_once_with('test_id', 'TestGallery')
        save.assert_not_called()

    def test_run_unpacks_queued_pair(self):
        """run() unpacks (path, results) and hands both to the background step."""
        path = "/test/gallery"
        results = {'gallery_id': 'test_id', 'gallery_name': 'TestGallery'}

        self.worker.completion_queue.put((path, results))
        self.worker.completion_queue.put(None)  # Stop signal

        with patch.object(self.worker, '_process_completion_background') as mock_process:
            self.worker.run()

            mock_process.assert_called_once_with(path, results)


if __name__ == '__main__':
    unittest.main()
